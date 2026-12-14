from __future__ import annotations

import glob
import os
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from io import StringIO
from pathlib import Path
from typing import Optional, Union

import numpy as np
import pandas as pd

from app.base_classes.base_processor import BaseProcessor
from app.ionosonde.ionosonde_downloader import IonosondeDownloader
from app.logging_config import logged_stage
from app.pipeline.datetime_range import (
    concat_dataframes,
    filter_dataframe_by_datetime_range,
    validate_datetime_range,
)
from app.storage.data_paths import DataPaths
from app.storage.raw_retention import raw_locked
from app.storage.timeseries import TimeSeriesStorage


_RAW_WINDOW_NAME = re.compile(
    r"[A-Z0-9_]{5}_foF2_hmF2_(\d{8})-(\d{8})_dmuf3000(?:_\d{8})?\.txt"
)


@dataclass
class _CachedStation:
    frames: list[pd.DataFrame] = field(default_factory=list)
    covered_days: set[date] = field(default_factory=set)


@dataclass(frozen=True)
class IonosondeParseConfig:
    """Parsing settings for autoscaled GIRO text files."""
    fof2_scale: float = 1.0
    hmf2_scale: float = 1.0


class IonosondeProcessor(BaseProcessor):
    def __init__(self, folder_path: str, config: Optional[IonosondeParseConfig] = None) -> None:
        super().__init__(folder_path)
        self.config = config or IonosondeParseConfig()

    # -------------------------
    # file picking
    # -------------------------

    def _build_patterns(
        self,
        date_value: Union[str, pd.Timestamp],
        station: Optional[str] = None,
    ) -> tuple[str, ...]:
        """
        Downloader creates: {station}_{product}_{dataset}_{YYYYMMDD}.txt

        If station is None:
          - search any station file matching the date first, then any txt.
        """
        if isinstance(date_value, pd.Timestamp):
            d = date_value.date()
        else:
            d = self._parse_date(str(date_value))
        day_anchor = d.strftime("%Y%m%d")

        if station:
            station = station.strip().upper()
            return (
                f"{station}_*_{day_anchor}.txt",
                f"{station}_foF2_hmF2_{day_anchor}.txt",
                f"{station}_*.txt",
            )

        return (
            f"*_*_{day_anchor}.txt",
            f"*_foF2_hmF2_{day_anchor}.txt",
            f"*_{day_anchor}.txt",
            "*.txt",
        )

    def _pick_existing_file(self, patterns: tuple[str, ...]) -> Optional[str]:
        for pat in patterns:
            matches = sorted(glob.glob(self._full_path(pat)))
            for path in matches:
                if self._is_non_empty_file(path):
                    return path
        return None

    def _range_cache(
        self, first_day: date, last_day: date, station: str | None
    ) -> dict[str, _CachedStation]:
        """Gather usable observations and days already requested from GIRO."""
        cached: dict[str, _CachedStation] = {}
        pattern = f"{station}_*.txt" if station else "*.txt"
        requested_days = pd.date_range(first_day, last_day).date
        from_time = pd.Timestamp(first_day)
        until_time = pd.Timestamp(last_day + timedelta(days=1))
        for path in sorted(glob.glob(self._full_path(pattern))):
            name = Path(path).name
            file_station = self._extract_station_code_from_path(path)
            if file_station and name.startswith(f"{file_station}_backend_"):
                continue
            window = _RAW_WINDOW_NAME.fullmatch(name)
            if window:
                try:
                    file_start, file_end = map(date.fromisoformat, window.groups())
                except ValueError:
                    continue
                if file_end < first_day or file_start > last_day or file_end < file_start:
                    continue
            frame = self._read_raw(path, station or file_station)
            if frame is None or not (code := frame.attrs.get("station_code")):
                continue
            source = cached.setdefault(code, _CachedStation())
            times = frame["datetime"]
            relevant = frame.loc[(times >= from_time) & (times < until_time)]
            if not relevant.empty:
                source.frames.append(relevant)
            if window:
                # The name records the query bounds, even if GIRO had no measurements on some days.
                source.covered_days.update(day for day in requested_days if file_start <= day <= file_end)
            else:
                source.covered_days.update(relevant["datetime"].dt.date)
        return cached

    # -------------------------
    # parsing helpers
    # -------------------------

    def _parse_downloaded_text(self, raw: str) -> pd.DataFrame:
        """
        Expected data section format:

        #Time                     CS   foF2 QD    hmF2 QD
        2025-10-28T00:00:00.000Z   0 11.800 //  232.5 //
        2025-10-28T00:07:30.000Z  95 11.575 //  232.5 //

        Parsed columns:
          - datetime
          - foF2
          - hmF2
        """
        try:
            df = pd.read_csv(
                StringIO(raw),
                sep=r"\s+",
                comment="#",
                header=None,
                names=["datetime", "CS", "foF2", "QD1", "hmF2", "QD2"],
                engine="python",
            )
        except Exception:
            return pd.DataFrame()

        if df.empty:
            return df

        df["datetime"] = pd.to_datetime(df["datetime"], utc=True, errors="coerce").dt.tz_localize(None)
        df["foF2"] = pd.to_numeric(df["foF2"], errors="coerce") * self.config.fof2_scale
        df["hmF2"] = pd.to_numeric(df["hmF2"], errors="coerce") * self.config.hmf2_scale

        df["foF2"] = df["foF2"].replace(0, np.nan)
        df["hmF2"] = df["hmF2"].replace(0, np.nan)

        df = (
            df.dropna(subset=["datetime"])
            [["datetime", "foF2", "hmF2"]]
            .sort_values("datetime")
            .groupby("datetime", as_index=False)
            .agg({"foF2": "last", "hmF2": "last"})
        )

        return df

    @staticmethod
    def _extract_station_code_from_path(path: str | None) -> str | None:
        if not path:
            return None

        filename = os.path.basename(path)
        match = re.match(r"([A-Z0-9_]{5})(?:_|\.)", filename)
        return match.group(1) if match else None

    @staticmethod
    def _parse_coord_token(token: str) -> tuple[float, str] | None:
        if not token:
            return None

        match = re.fullmatch(
            r"\s*(?P<value>\d+(?:\.\d+)?)(?P<hemisphere>[NSEW])\s*",
            str(token).upper(),
        )

        if not match:
            return None

        return float(match.group("value")), match.group("hemisphere")

    @classmethod
    def _normalize_geo_coordinate(cls, token: str, axis: str) -> float | None:
        parsed = cls._parse_coord_token(token)
        if parsed is None:
            return None

        value, hemisphere = parsed
        axis = axis.lower().strip()

        if axis == "lat":
            if hemisphere not in {"N", "S"}:
                raise ValueError(f"Invalid latitude hemisphere: {hemisphere}")

            if not 0 <= value <= 90:
                raise ValueError(f"Latitude out of range: {value}")

            return value if hemisphere == "N" else -value

        if axis == "lon":
            if hemisphere not in {"E", "W"}:
                raise ValueError(f"Invalid longitude hemisphere: {hemisphere}")

            if not 0 <= value <= 360:
                raise ValueError(f"Longitude out of range: {value}")

            signed_value = value if hemisphere == "E" else -value

            if signed_value > 180:
                signed_value -= 360

            if signed_value < -180:
                signed_value += 360

            return signed_value

        raise ValueError(f"Unsupported coordinate axis: {axis}")
    
    @classmethod
    def _extract_station_metadata(
        cls,
        raw: str,
        path: str | None = None,
    ) -> dict[str, str | float | None]:
        station_code = cls._extract_station_code_from_path(path)
        station_name = None
        lat = None
        lon = None

        location_pattern = re.compile(
            r"#\s*Location:\s*GEO\s*\(?\s*"
            r"(?P<lat>\d+(?:\.\d+)?)\s*(?P<lat_hemi>[NS])\s+"
            r"(?P<lon>\d+(?:\.\d+)?)\s*(?P<lon_hemi>[EW])\s*\)?\s*,\s*"
            r"URSI-Code\s+(?P<code>[A-Z0-9_]{5})"
            r"(?:[,\s]+(?P<name>.*))?"
        )

        for line in raw.splitlines():
            match = location_pattern.match(line.strip())
            if not match:
                continue

            lat = cls._normalize_geo_coordinate(match.group("lat") + match.group("lat_hemi"), "lat")
            lon = cls._normalize_geo_coordinate(match.group("lon") + match.group("lon_hemi"), "lon")
            station_code = match.group("code") or station_code
            station_name = (match.group("name") or "").strip() or None
            break

        return {
            "code": station_code,
            "name": station_name,
            "lat": lat,
            "lon": lon,
        }

    def _read_raw(self, path: str, station: str | None) -> pd.DataFrame | None:
        try:
            raw = Path(path).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return None
        metadata = self._extract_station_metadata(raw, path)
        if station and metadata["code"] != station.strip().upper():
            return None
        frame = self._parse_downloaded_text(raw)
        if frame.empty:
            return None
        frame.attrs.update({f"station_{key}": value for key, value in metadata.items()})
        return frame

    @staticmethod
    def _compute_q_local_time_mean(
        df_window: pd.DataFrame,
        target_day: date,
        days_range: int,
        value_col: str,
        q_col: str,
    ) -> pd.DataFrame:
        """
        Compute climatological mean using same local time across ±days_range days.
        """

        if df_window is None or df_window.empty:
            return df_window

        tmp = df_window.copy()
        tmp = tmp.sort_values("datetime").reset_index(drop=True)

        tmp["datetime"] = pd.to_datetime(tmp["datetime"], errors="coerce")
        tmp = tmp.dropna(subset=["datetime"])

        tmp[value_col] = pd.to_numeric(tmp[value_col], errors="coerce")

        tmp["tod"] = tmp["datetime"].dt.time

        mask_target = tmp["datetime"].dt.date == target_day
        out = tmp.loc[mask_target].copy()

        if out.empty:
            return out.drop(columns=[c for c in out.columns if c == q_col], errors="ignore")

        q_values = []

        d0 = target_day - timedelta(days=days_range)
        d1 = target_day + timedelta(days=days_range)

        for _, row in out.iterrows():
            tod = row["tod"]

            mask = (
                (tmp["datetime"].dt.date >= d0)
                & (tmp["datetime"].dt.date <= d1)
                & (tmp["tod"] == tod)
            )

            q_values.append(tmp.loc[mask, value_col].mean())

        out[q_col] = pd.Series(q_values, index=out.index).astype("float64").round(1)

        return out.drop(columns=["tod"])

    @staticmethod
    def _add_deltas(df: pd.DataFrame) -> pd.DataFrame:
        out = df.copy()
        out["dfoF2"] = out["foF2"] - out["foF2q"]
        out["dhmF2"] = out["hmF2"] - out["hmF2q"]

        denom = out["foF2q"].replace({0.0: np.nan})
        out["dfoF2p"] = (out["dfoF2"] / denom) * 100.0

        return out

    # -------------------------
    # public
    # -------------------------

    @logged_stage("processing", entry=False)
    @raw_locked
    def load(
        self,
        target_date: Union[str, date, datetime],
        station: Optional[str] = None,
        days_range: int = 13,
    ) -> Optional[pd.DataFrame]:
        """
        If station is None, picks the first non-empty file matching the target date.
        """
        target_day = self._coerce_date(target_date)

        patterns = self._build_patterns(date_value=str(target_day), station=station)
        path = self._pick_existing_file(patterns)
        if path is None or (df := self._read_raw(path, station)) is None:
            return None
        return self._process_day(df, target_day, days_range)

    def _process_day(self, df: pd.DataFrame, target_day: date, days_range: int) -> pd.DataFrame | None:
        dt0 = pd.Timestamp(target_day - timedelta(days=days_range))
        dt1 = pd.Timestamp(target_day + timedelta(days=days_range + 1))
        df_window = df[(df["datetime"] >= dt0) & (df["datetime"] < dt1)].copy()
        if not df_window["datetime"].dt.date.eq(target_day).any():
            return None

        out = self._compute_q_local_time_mean(
            df_window,
            target_day,
            days_range,
            "foF2",
            "foF2q",
        )

        out_hm = self._compute_q_local_time_mean(
            df_window,
            target_day,
            days_range,
            "hmF2",
            "hmF2q",
        )

        out["hmF2q"] = out_hm["hmF2q"].values

        out = self._add_deltas(out)

        out = (
            out[
                ["datetime", "foF2", "foF2q", "dfoF2", "dfoF2p", "hmF2", "hmF2q", "dhmF2"]
            ]
            .sort_values("datetime")
            .reset_index(drop=True)
        )

        out.attrs.update(df.attrs)
        return out

    @logged_stage("processing", entry=False)
    @raw_locked
    def load_range(
        self,
        start_datetime: str | datetime | pd.Timestamp,
        end_datetime: str | datetime | pd.Timestamp,
        station: str | None = None,
        days_range: int = 13,
        *,
        downloader: IonosondeDownloader | None = None,
    ) -> pd.DataFrame | None:
        """Reuse local windows, or request the full padded range once if needed."""
        start_dt, end_dt = validate_datetime_range(start_datetime, end_datetime)
        if days_range < 0:
            raise ValueError("days_range must be non-negative")
        padding = timedelta(days=days_range)
        first_day, last_day = start_dt.date() - padding, end_dt.date() + padding
        requested_days = set(pd.date_range(first_day, last_day).date)
        station = station.strip().upper() if station else None
        cached = self._range_cache(first_day, last_day, station)
        if station is None:
            available = [
                code for code, source in cached.items()
                if any(frame["datetime"].between(start_dt, end_dt).any() for frame in source.frames)
            ]
            # Prefer a complete local station to one that would need a download.
            station = next(
                (code for code in available if requested_days <= cached[code].covered_days),
                available[0] if available else None,
            )

        source = cached.get(station, _CachedStation())
        if downloader is not None and not requested_days <= source.covered_days:
            report = downloader.download_range(
                start_dt, end_dt, station=station, days_range=days_range
            )
            if report.output_path:
                frame = self._read_raw(report.output_path, report.station)
                if frame is not None:
                    source = cached.get(report.station, source)
                    source.frames.append(frame)

        raw = concat_dataframes(source.frames)
        if raw is None:
            return None
        raw.attrs.update(source.frames[-1].attrs)
        result = concat_dataframes(
            self._process_day(raw, day.date(), days_range)
            for day in pd.date_range(start_dt.date(), end_dt.date())
        )
        return filter_dataframe_by_datetime_range(result, start_dt, end_dt)

    @staticmethod
    def save_processed(paths: DataPaths, frame: pd.DataFrame) -> Path:
        """Save new observations in the CSV for the frame's station."""
        station = frame.attrs.get("station_code")
        if not station:
            raise ValueError("Cannot save GIRO data without a station code")
        path = paths.giro_station_file(station)
        TimeSeriesStorage(path).merge(frame, append_only=True)
        return path
