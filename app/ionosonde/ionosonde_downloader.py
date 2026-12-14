from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple, Union

import requests

from app.base_classes.base_downloader import BaseDownloader
from app.logging_config import get_logger, logged_stage
from app.pipeline.datetime_range import validate_datetime_range
from app.storage.raw_retention import raw_locked

logger = get_logger(__name__)


class TemporaryNetworkError(Exception):
    """Temporary network-related error."""
    pass


class DataFetchError(Exception):
    """Non-retryable data fetch error."""
    pass


@dataclass(frozen=True)
class StationDownloadReport:
    station: str
    start: date
    end: date
    requested_days: int
    downloaded_days: int
    output_path: Optional[str]
    skipped_reason: Optional[str]


class IonosondeDownloader(BaseDownloader):
    BASE_URL: str = "https://lgdc.uml.edu/fastchar/getbest"
    STATIONS_PAGE: str = "https://giro.uml.edu/didbase/scaled.php"

    def __init__(
        self,
        out_dir: str = ".",
        timeout: float = 60.0,
        allow_insecure_ssl: bool = False,
    ) -> None:
        super().__init__(out_dir=out_dir)
        self.timeout = timeout

        self._headers = {
            "User-Agent": (
                "Mozilla/5.0 (X11; Linux x86_64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/120.0 Safari/537.36"
            )
        }

        self._session = requests.Session()
        self._session.headers.update(self._headers)
        # Applies to both the station directory and measurement downloads.
        self._session.verify = not allow_insecure_ssl

        self._availability_cache: Dict[Tuple[str, str], Set[str]] = {}

    # -------------------------
    # date helpers
    # -------------------------

    @staticmethod
    def _parse_date(d: Union[str, date, datetime]) -> date:
        """Normalize input value to date."""
        if isinstance(d, date) and not isinstance(d, datetime):
            return d
        if isinstance(d, datetime):
            return d.date()
        if isinstance(d, str):
            return datetime.strptime(d, "%Y-%m-%d").date()
        raise TypeError(f"Дата должна быть str/date/datetime, получено: {type(d)!r}")

    @staticmethod
    def _daterange(d0: date, d1: date) -> Iterable[date]:
        cur = d0
        while cur <= d1:
            yield cur
            cur += timedelta(days=1)

    # -------------------------
    # http helpers
    # -------------------------

    def _get_with_retries(
        self,
        url: str,
        max_attempts: int = 5,
        base_delay: float = 1.5,
    ) -> requests.Response:
        """Perform GET request with retries for temporary network/server errors."""
        last_exc: Optional[Exception] = None

        for attempt in range(1, max_attempts + 1):
            try:
                resp = self._session.get(url, timeout=self.timeout)
                resp.raise_for_status()
                return resp

            except requests.exceptions.SSLError as exc:
                raise DataFetchError(str(exc)) from exc

            except (
                requests.exceptions.ConnectionError,
                requests.exceptions.Timeout,
            ) as exc:
                last_exc = exc
                if attempt == max_attempts:
                    raise TemporaryNetworkError(str(exc)) from exc
                logger.warning("GIRO request retry", extra={"event": "download_retry", "context": {"attempt": attempt, "delay_seconds": base_delay * attempt}, "error": {"type": type(exc).__name__, "message": str(exc)}})
                time.sleep(base_delay * attempt)

            except requests.exceptions.HTTPError as exc:
                status = exc.response.status_code if exc.response is not None else None

                if status is not None and 500 <= status < 600:
                    last_exc = exc
                    if attempt == max_attempts:
                        raise TemporaryNetworkError(f"HTTP {status}: {exc}") from exc
                    logger.warning("GIRO server retry", extra={"event": "download_retry", "context": {"attempt": attempt, "status": status}})
                    time.sleep(base_delay * attempt)
                    continue

                raise DataFetchError(str(exc)) from exc

            except requests.RequestException as exc:
                raise DataFetchError(str(exc)) from exc

        raise TemporaryNetworkError(str(last_exc))

    def _get_text(self, url: str) -> str:
        """Fetch URL and return text content."""
        resp = self._get_with_retries(url)
        return resp.text

    # -------------------------
    # station discovery
    # -------------------------

    def _list_all_stations(self) -> List[str]:
        """Retrieve valid URSI station codes from GIRO page."""
        try:
            html = self._get_text(self.STATIONS_PAGE)
            codes = list(dict.fromkeys(re.findall(r"\(([A-Z0-9_]{5})\)", html)))
            if codes:
                return codes
            reason = "Station directory returned no URSI codes"
        except (TemporaryNetworkError, DataFetchError) as exc:
            reason = str(exc)

        # Keep automatic selection usable during directory outages. Each
        # candidate is still checked against live data for the requested dates.
        snapshot = json.loads(Path(__file__).with_name("stations.json").read_text())
        logger.warning(
            "GIRO station directory unavailable; using bundled station list",
            extra={"event": "station_directory_fallback", "context": {"reason": reason}},
        )
        return snapshot["stations"]

    # -------------------------
    # availability check
    # -------------------------

    def _build_query_url(
        self,
        station: str,
        from_dt: datetime,
        to_dt: datetime,
        char_names: Iterable[str],
        dmuf: int = 3000,
    ) -> str:
        """Build GIRO query URL preserving current URL format."""
        from_str = from_dt.strftime("%Y-%m-%dT%H:%M:%S")
        to_str = to_dt.strftime("%Y-%m-%dT%H:%M:%S")
        char_params = ",".join(list(char_names))

        params = [
            f"ursiCode={station}",
            f"charName={char_params}",
            f"DMUF={dmuf}",
            f"fromDate={from_str}",
            f"toDate={to_str}",
        ]
        return f"{self.BASE_URL}?{'&'.join(params)}"

    def _fetch_data_text(
        self,
        station: str,
        from_dt: datetime,
        to_dt: datetime,
        char_names: Iterable[str],
        dmuf: int,
    ) -> str:
        """Fetch data text from GIRO with retries."""
        url = self._build_query_url(station, from_dt, to_dt, char_names, dmuf)
        resp = self._get_with_retries(url)
        return resp.text

    @staticmethod
    def _measurement_times(data_text: str) -> Iterable[datetime]:
        for line in data_text.splitlines():
            if not line or line.startswith("#"):
                continue

            parts = line.split()
            if not parts:
                continue

            ts = parts[0]
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z?", ts):
                try:
                    yield datetime.fromisoformat(ts.removesuffix("Z"))
                except ValueError:
                    continue

    def _parse_unique_days(self, data_text: str) -> set[str]:
        """Extract unique YYYY-MM-DD dates from GIRO response."""
        return {stamp.date().isoformat() for stamp in self._measurement_times(data_text)}

    def _station_has_min_days(
        self,
        station: str,
        d0: date,
        d1: date,
        min_days_present: int,
        char_names: Iterable[str],
        dmuf: int,
    ) -> bool:
        """Check whether station has enough data days in the requested range."""
        from_dt = datetime.combine(d0, datetime.min.time())
        to_dt = datetime.combine(d1, datetime.max.time().replace(microsecond=0))

        text = self._fetch_data_text(station, from_dt, to_dt, char_names, dmuf)
        unique_days = self._parse_unique_days(text)
        return len(unique_days) >= min_days_present

    # -------------------------
    # public API
    # -------------------------

    @logged_stage("download", entry=False)
    @raw_locked
    def download(
        self,
        target_date: Union[str, date, datetime],
        char_names: Iterable[str] = ['foF2', 'hmF2'],
        station: Optional[str] = None,
        days_range: int = 13,
        min_days_present: int = 1,
        filename: Optional[str] = None,
        dmuf: int = 3000,
    ) -> StationDownloadReport:
        """Download ionosonde data for target date and station."""
        center = self._parse_date(target_date)
        d0 = center - timedelta(days=days_range)
        d1 = center + timedelta(days=days_range)
        requested_days = (d1 - d0).days + 1

        chars_list = list(char_names)

        selected_station: Optional[str] = None

        if station is None:
            all_stations = self._list_all_stations()
            if not all_stations:
                raise RuntimeError(
                    "Не удалось получить список станций автоматически. "
                    "Передайте station явно."
                )

            network_errors = 0

            for st in all_stations:
                try:
                    if self._station_has_min_days(
                        st, d0, d1, min_days_present, chars_list, dmuf
                    ):
                        selected_station = st
                        break

                except TemporaryNetworkError as exc:
                    network_errors += 1
                    logger.warning("Station network failure", extra={"event": "station_unavailable", "context": {"station": st}, "error": {"type": type(exc).__name__, "message": str(exc)}})
                    continue

                except DataFetchError as exc:
                    logger.warning("Station data unavailable", extra={"event": "station_unavailable", "context": {"station": st}})
                    continue

                except Exception as exc:
                    logger.warning("Station acquisition failed", extra={"event": "station_unavailable", "context": {"station": st}, "error": {"type": type(exc).__name__, "message": str(exc)}})
                    continue

            if selected_station is None:
                if network_errors > 0:
                    raise RuntimeError(
                        "Не удалось автоматически выбрать станцию: "
                        "во время проверки были временные сетевые ошибки при обращении к GIRO."
                    )

                raise RuntimeError(
                    f"Не найдено ни одной станции с >= {min_days_present} днями данных "
                    f"в диапазоне {d0.isoformat()}–{d1.isoformat()}."
                )
        else:
            selected_station = station.strip().upper()

        return self._download_for_station(
            station=selected_station,
            center=center,
            d0=d0,
            d1=d1,
            requested_days=requested_days,
            min_days_present=min_days_present,
            filename=filename,
            char_names=chars_list,
            dmuf=dmuf,
        )

    @logged_stage("download", entry=False)
    @raw_locked
    def download_range(
        self,
        start_datetime: str | datetime,
        end_datetime: str | datetime,
        *,
        station: str | None = None,
        days_range: int = 13,
    ) -> StationDownloadReport:
        """Save one response for the plotted range and its background days."""
        start, end = validate_datetime_range(start_datetime, end_datetime)
        if days_range < 0:
            raise ValueError("days_range must be non-negative")
        padding = timedelta(days=days_range)
        d0, d1 = start.date() - padding, end.date() + padding
        candidates = [station.strip().upper()] if station else self._list_all_stations()
        for candidate in candidates:
            report = self._download_for_station(
                station=candidate,
                center=None,
                d0=d0,
                d1=d1,
                requested_days=(d1 - d0).days + 1,
                min_days_present=1,
                filename=None,
                char_names=("foF2", "hmF2"),
                dmuf=3000,
                target_range=None if station else (start, end),
            )
            if station or report.output_path:
                return report
        raise RuntimeError(f"Не найдено ни одной станции с данными в диапазоне {start}–{end}.")

    def _download_for_station(
        self,
        station: str,
        center: date | None,
        d0: date,
        d1: date,
        requested_days: int,
        min_days_present: int,
        filename: str | None,
        char_names: Iterable[str],
        dmuf: int,
        target_range: tuple[datetime, datetime] | None = None,
    ) -> StationDownloadReport:
        """Download data for explicitly selected station."""
        if filename is None:
            center_suffix = f"_{center:%Y%m%d}" if center is not None else ""
            filename_local = (
                f"{station}_{'_'.join(char_names)}_"
                f"{d0:%Y%m%d}-{d1:%Y%m%d}_dmuf{dmuf}{center_suffix}.txt"
            )
        else:
            root, ext = os.path.splitext(filename)
            ext = ext or ".txt"
            filename_local = f"{root}_{station}{ext}"

        existing_file = self._get_existing_file(filename_local)
        downloaded_days = 0
        if existing_file:
            try:
                text = Path(existing_file).read_text(encoding="utf-8")
                cached_days = self._parse_unique_days(text)
                downloaded_days = sum(d0.isoformat() <= day <= d1.isoformat() for day in cached_days)
            except (OSError, UnicodeError):
                existing_file = None
            if not downloaded_days or downloaded_days < min_days_present:
                existing_file = None

        if not existing_file:
            from_dt = datetime.combine(d0, datetime.min.time())
            to_dt = datetime.combine(d1, datetime.max.time().replace(microsecond=0))
            try:
                text = self._fetch_data_text(station, from_dt, to_dt, char_names, dmuf)
            except TemporaryNetworkError as exc:
                return StationDownloadReport(
                    station=station,
                    start=d0,
                    end=d1,
                    requested_days=requested_days,
                    downloaded_days=0,
                    output_path=None,
                    skipped_reason=f"Временная сетевая ошибка при загрузке данных: {exc}",
                )
            except Exception as exc:
                return StationDownloadReport(
                    station=station,
                    start=d0,
                    end=d1,
                    requested_days=requested_days,
                    downloaded_days=0,
                    output_path=None,
                    skipped_reason=f"Ошибка загрузки данных: {exc}",
                )
            downloaded_days = len(self._parse_unique_days(text))

        skipped_reason = None
        if not downloaded_days or downloaded_days < min_days_present:
            skipped_reason = (
                f"Недостаточно данных в окне (downloaded_days={downloaded_days} "
                f"< min_days_present={min_days_present})"
            )
        elif target_range is not None:
            start, end = target_range
            if not any(start <= stamp <= end for stamp in self._measurement_times(text)):
                skipped_reason = "Нет данных в интервале построения."

        if skipped_reason:
            return StationDownloadReport(
                station=station,
                start=d0,
                end=d1,
                requested_days=requested_days,
                downloaded_days=downloaded_days,
                output_path=None,
                skipped_reason=skipped_reason,
            )

        out_path = existing_file or self._write_text_file(filename_local, text)

        return StationDownloadReport(
            station=station,
            start=d0,
            end=d1,
            requested_days=requested_days,
            downloaded_days=downloaded_days,
            output_path=out_path,
            skipped_reason=None,
        )
