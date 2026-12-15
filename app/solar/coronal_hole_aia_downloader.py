"""Download one nearest AIA Synoptic FITS beside each boundary TXT."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import shutil
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from itertools import islice
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from urllib.parse import urljoin, urlsplit

import requests
from astropy.io import fits
from filelock import FileLock

from app.solar.archive_request_pacer import ArchiveRequestPacer
from app.solar.sdo import drms_time

logger = logging.getLogger(__name__)
BASE_URL = "https://jsoc1.stanford.edu/data/aia/synoptic/"


def boundary_time(path):
    """Use the observation's UTC clock, never the directory or filename date."""
    with Path(path).open(encoding="utf-8") as stream:
        for line in stream:
            match = re.fullmatch(r"\s*Date\(utime\):\s*(\d{8}_\d{6})\s*", line)
            if match:
                return datetime.strptime(match[1], "%Y%m%d_%H%M%S").replace(tzinfo=UTC)
    raise ValueError(f"Missing Date(utime) in {path}")


def boundary_files(directory, *, start_year=None, end_year=None, newest_first=True):
    """Stream boundary files, optionally restricting top-level YYYY directories."""
    directory = Path(directory)
    filter_years = start_year is not None or end_year is not None
    first_year = start_year if start_year is not None else 1
    last_year = end_year if end_year is not None else 9999
    for folder, directories, filenames in os.walk(directory):
        directories.sort(reverse=newest_first)
        if filter_years and Path(folder) == directory:
            directories[:] = [
                name
                for name in directories
                if re.fullmatch(r"[0-9]{4}", name)
                and first_year <= int(name) <= last_year
            ]
            continue
        for name in sorted(filenames, reverse=newest_first):
            if name.startswith("arm_ch_location_") and name.endswith(".txt"):
                yield Path(folder) / name


class _Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hrefs = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "a":
            self.hrefs.extend(value for key, value in attrs if key == "href" and value)


class CoronalHoleAIADownloader:
    def __init__(
        self,
        root="files",
        *,
        tolerance_seconds=60,
        wavelength=193,
        session=None,
        pacer=None,
    ):
        if not math.isfinite(tolerance_seconds) or tolerance_seconds <= 0:
            raise ValueError("tolerance_seconds must be finite and positive")
        if type(wavelength) is not int or not 1 <= wavelength <= 9999:
            raise ValueError("wavelength must be an integer between 1 and 9999")
        self.root = Path(root).resolve()
        self.tolerance = tolerance_seconds
        self.wavelength = wavelength
        self._suffix = f"{wavelength:04d}.fits"
        self._image_name = re.compile(r"AIA(\d{8})_(\d{4})_" + re.escape(self._suffix))
        self.session = session if session is not None else requests.Session()
        self._owned_session = session is None
        self._pacer = pacer if pacer is not None else ArchiveRequestPacer()
        self._hours = {}
        if self._owned_session:
            self.session.headers["User-Agent"] = (
                "Polar-lights/1.0 (AIA Synoptic archive)"
            )

    def __enter__(self):
        return self

    def __exit__(self, *args):
        if self._owned_session:
            self.session.close()

    @staticmethod
    def _retry_after(value):
        if not value:
            return 0
        try:
            return max(0.0, float(value))
        except ValueError:
            try:
                return max(
                    0.0,
                    (parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds(),
                )
            except (TypeError, ValueError, OverflowError):
                return 0

    def _get(self, url, destination=None):
        """Pace each attempt; retry transient failures and honor Retry-After."""
        for attempt in range(3):
            self._pacer.wait()
            retry_after = 0
            try:
                with self.session.get(url, stream=True, timeout=(15, 90)) as response:
                    if response.status_code in (404, 410):
                        return None
                    retry_after = self._retry_after(response.headers.get("Retry-After"))
                    response.raise_for_status()
                    if destination is None:
                        return response.text
                    size = 0
                    with destination.open("wb") as stream:
                        for chunk in response.iter_content(1024 * 1024):
                            size += len(chunk)
                            stream.write(chunk)
                    expected = response.headers.get("Content-Length")
                    if not size or (
                        expected
                        and not response.headers.get("Content-Encoding")
                        and size != int(expected)
                    ):
                        raise OSError("Incomplete FITS transfer")
                    return destination
            except (requests.RequestException, OSError) as exc:
                if destination is not None:
                    destination.unlink(missing_ok=True)
                status = getattr(getattr(exc, "response", None), "status_code", None)
                if attempt == 2 or (
                    status is not None and status < 500 and status not in (403, 429)
                ):
                    raise
                delay = max(30.0 * 2**attempt, retry_after)
                logger.warning(
                    "Ошибка запроса %s; повтор через %.0f с: %s",
                    url,
                    delay,
                    type(exc).__name__,
                )
                self._pacer._pause(delay)
        raise RuntimeError(f"Could not fetch {url}")

    def _hour_images(self, hour):
        url = BASE_URL + f"{hour:%Y/%m/%d}/H{hour:%H}00/"
        if url not in self._hours:
            html = self._get(url)
            images = []
            if html is not None:
                parser = _Links()
                parser.feed(html)
                directory = urlsplit(url)
                for href in parser.hrefs:
                    image_url = urljoin(url, href)
                    parsed = urlsplit(image_url)
                    path = PurePosixPath(parsed.path)
                    match = self._image_name.fullmatch(path.name)
                    if (
                        not match
                        or parsed.netloc != directory.netloc
                        or str(path.parent) + "/" != directory.path
                    ):
                        continue
                    try:
                        timestamp = datetime.strptime(
                            "".join(match.groups()), "%Y%m%d%H%M"
                        ).replace(tzinfo=UTC)
                    except ValueError:
                        continue
                    if timestamp.replace(minute=0) == hour:
                        images.append((timestamp, image_url))
            self._hours[url] = sorted(set(images))
        return self._hours[url]

    def _candidates(self, target):
        start = target - timedelta(seconds=self.tolerance)
        end = target + timedelta(seconds=self.tolerance)
        hour = start.replace(minute=0, second=0, microsecond=0)
        images = []
        while hour <= end:
            images.extend(
                (stamp, url)
                for stamp, url in self._hour_images(hour)
                if start <= stamp <= end
            )
            hour += timedelta(hours=1)
        return sorted(
            images, key=lambda item: (abs((item[0] - target).total_seconds()), item[0])
        )

    def _fits_time(self, path, target):
        """Read only headers; skip unsuitable/incomplete files without sidecars."""
        try:
            size = path.stat().st_size
            if size < 2880 or size % 2880:
                return None
            with fits.open(path, memmap=True) as hdus:
                for hdu in hdus:
                    header = hdus[0].header.copy()
                    header.update(hdu.header)
                    if (
                        header.get("NAXIS") != 2
                        or header.get("NAXIS1") != 1024
                        or header.get("NAXIS2") != 1024
                    ):
                        continue
                    info = hdu.fileinfo()
                    if info is None or size < info["datLoc"] + info["datSpan"]:
                        return None
                    if float(header.get("WAVELNTH", -1)) != self.wavelength:
                        return None
                    observed = (
                        header.get("T_OBS")
                        or header.get("DATE-OBS")
                        or header["DATE_OBS"]
                    )
                    actual = drms_time(observed).utc.to_datetime(timezone=UTC)
                    if abs((actual - target).total_seconds()) <= self.tolerance:
                        return actual
        except (OSError, ValueError, KeyError, TypeError):
            return None
        return None

    def _cached(self, source, target):
        for path in source.parent.glob(f"AIA????????_????_{self._suffix}"):
            if (
                self._image_name.fullmatch(path.name)
                and self._fits_time(path, target) is not None
            ):
                return path
        return None

    @staticmethod
    def _copy_fits(source, destination):
        # Only the final FITS is written next to the boundary file.
        try:
            shutil.copyfile(source, destination)
            with source.open("rb") as original, destination.open("rb") as saved:
                if (
                    hashlib.file_digest(original, "sha256").digest()
                    != hashlib.file_digest(saved, "sha256").digest()
                ):
                    raise OSError("Saved FITS differs from the download")
        except BaseException:
            destination.unlink(missing_ok=True)
            raise

    def _update_missing_report(self, path, target=None, *, missing=False):
        channel = str(self.wavelength)
        with FileLock(path.with_name(f".{path.name}.lock"), timeout=30):
            try:
                report = json.loads(path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                report = {}
            if not isinstance(report, dict):
                raise TypeError(f"{path} must contain a JSON object")
            dates = report.get(channel, [])
            if not isinstance(dates, list) or not all(
                isinstance(date, str) for date in dates
            ):
                raise TypeError(
                    f"{path}: expected a list of timestamps for {channel} Å"
                )

            updated = set(dates)
            if target is not None:
                timestamp = target.isoformat(timespec="seconds").replace("+00:00", "Z")
                if missing:
                    updated.add(timestamp)
                else:
                    updated.discard(timestamp)
            sorted_dates = sorted(updated)
            if report.get(channel) == sorted_dates:
                return
            report[channel] = sorted_dates

            temporary = path.with_name(f".{path.name}.part")
            try:
                with temporary.open("w", encoding="utf-8") as stream:
                    json.dump(report, stream, indent=2, sort_keys=True)
                    stream.write("\n")
                    stream.flush()
                    os.fsync(stream.fileno())
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)

    def download(
        self,
        *,
        data_dir=None,
        dry_run=False,
        limit=None,
        start_year=None,
        end_year=None,
        newest_first=True,
        record_missing=False,
    ):
        """One streaming pass: a nearby hour listing and one selected FITS per TXT."""
        data_dir = Path(data_dir).resolve() if data_dir else self.root
        if not data_dir.is_dir():
            raise ValueError(f"Data directory does not exist: {data_dir}")
        if limit is not None and (not isinstance(limit, int) or limit < 1):
            raise ValueError("limit must be a positive integer")
        for name, year in (("start_year", start_year), ("end_year", end_year)):
            if year is not None and (type(year) is not int or not 1 <= year <= 9999):
                raise ValueError(f"{name} must be an integer between 1 and 9999")
        if start_year is not None and end_year is not None and start_year > end_year:
            raise ValueError("start_year must be <= end_year")
        stats = {"downloaded": 0, "cached": 0, "planned": 0, "missing": 0, "errors": 0}
        logger.info(
            "AIA Synoptic %d Å | папка границ КД: %s", self.wavelength, data_dir
        )
        report_path = (
            data_dir / "missing_aia.json" if record_missing and not dry_run else None
        )
        if report_path is not None:
            self._update_missing_report(report_path)
        found = False
        paths = boundary_files(
            data_dir,
            start_year=start_year,
            end_year=end_year,
            newest_first=newest_first,
        )
        for source in islice(paths, limit) if limit else paths:
            found = True
            missing = None
            try:
                target = boundary_time(source)
                logger.info(
                    "Границы КД: %s | время: %s UTC",
                    source,
                    target.strftime("%Y-%m-%d %H:%M:%S"),
                )
                cached = self._cached(source, target)
                if cached is not None:
                    missing = False
                    stats["cached"] += 1
                    logger.info("Уже скачан, пропускаем: %s", cached)
                    continue
                if dry_run:
                    stats["planned"] += 1
                    logger.info(
                        "План: один *_%s в пределах ±%g с, рядом с %s",
                        self._suffix,
                        self.tolerance,
                        source,
                    )
                    continue
                self._pacer.context = (
                    f"AIA {self.wavelength} | {target:%Y-%m-%d %H:%M:%S} UTC"
                )
                logger.info(
                    "Ищем ближайший Synoptic FITS в пределах ±%g с", self.tolerance
                )
                candidates = self._candidates(target)
                with TemporaryDirectory(prefix="polar-aia-") as temporary:
                    for stamp, url in candidates:
                        destination = source.with_name(
                            PurePosixPath(urlsplit(url).path).name
                        )
                        logger.info(
                            "Скачиваем: %s | время в имени: %s UTC | отклонение: %+.0f с",
                            url,
                            stamp.strftime("%Y-%m-%d %H:%M:%S"),
                            (stamp - target).total_seconds(),
                        )
                        raw = Path(temporary) / destination.name
                        if self._get(url, raw) is None:
                            continue
                        actual = self._fits_time(raw, target)
                        if actual is None:
                            logger.warning(
                                "FITS не прошёл проверку времени, канала или формата: %s",
                                url,
                            )
                            continue
                        self._copy_fits(raw, destination)
                        missing = False
                        stats["downloaded"] += 1
                        logger.info(
                            "СОХРАНЁН: %s | %.1f МиБ | кадр: %s UTC | отклонение: %+.3f с",
                            destination,
                            destination.stat().st_size / 1024**2,
                            actual.strftime("%Y-%m-%d %H:%M:%S.%f"),
                            (actual - target).total_seconds(),
                        )
                        break
                    else:
                        missing = True
                        stats["missing"] += 1
                        logger.warning(
                            "Нет подходящего AIA Synoptic %d для %s UTC в пределах ±%g с",
                            self.wavelength,
                            target.isoformat(),
                            self.tolerance,
                        )
            except (
                Exception
            ):  # Retry failed dates on the next run; continue other files.
                stats["errors"] += 1
                logger.exception("AIA НЕ СОХРАНЁН для %s", source)
            finally:
                if report_path is not None and missing is not None:
                    self._update_missing_report(report_path, target, missing=missing)
        if not found:
            logger.warning("Файлы arm_ch_location_*.txt не найдены в %s", data_dir)
        return stats
