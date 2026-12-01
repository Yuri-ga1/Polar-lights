"""Acquire the daily IONEX files needed for an explicit list of UTC maps."""

from __future__ import annotations

import re
from datetime import UTC, datetime

from app.logging_config import logged_stage
from app.simurg.gim_downloader import GimDownloader
from app.simurg.gim_processor import GimProcessor
from app.storage.data_paths import DataPaths
from app.storage.map_storage import HDF5MapStorage

MAX_GIM_DAYS = 7
MAX_GIM_MAPS = 12
GIM_TIME_FORMAT = "%Y-%m-%d %H:%M:%S"


def validate_gim_plot_times(plot_times) -> list[datetime]:
    if not isinstance(plot_times, (list, tuple)):
        raise TypeError("gim_plot_times must be a non-empty list of UTC timestamps")
    requested = set()
    for index, value in enumerate(plot_times):
        if not isinstance(value, str) or not re.fullmatch(
            r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", value
        ):
            raise ValueError(
                f"gim_plot_times[{index}]: expected YYYY-MM-DD HH:MM:SS (UTC), got {value!r}"
            )
        try:
            requested.add(datetime.strptime(value, GIM_TIME_FORMAT).replace(tzinfo=UTC))
        except ValueError as exc:
            raise ValueError(
                f"gim_plot_times[{index}]: invalid UTC timestamp {value!r}"
            ) from exc
    if not requested:
        raise ValueError("gim_plot_times must not be empty")
    days = {value.date() for value in requested}
    if len(days) > MAX_GIM_DAYS:
        raise ValueError(
            f"GIM allows at most {MAX_GIM_DAYS} unique dates; got {len(days)}"
        )
    if len(requested) > MAX_GIM_MAPS:
        raise ValueError(
            f"GIM allows at most {MAX_GIM_MAPS} unique maps; got {len(requested)}"
        )
    return sorted(requested)


@logged_stage("processing", entry=True)
def prepare_gim_data(plot_times, download_dir="files", product_type="uqrg"):
    requested = validate_gim_plot_times(plot_times)
    days = sorted({value.date() for value in requested})
    paths = DataPaths.from_root(download_dir)
    folder = paths.raw_source("gim")
    downloader = GimDownloader(out_dir=str(folder), gim_type=product_type)
    processor = GimProcessor(folder_path=folder, gim_type=product_type)
    merged = {}
    for day in days:
        try:
            downloader.download(day.isoformat())
            daily = processor.load(day, strict=True)
        except Exception as exc:
            raise RuntimeError(f"GIM {day}: {exc}") from exc
        for timestamp, values in daily.items():
            # Neighbouring daily files can both contain the same midnight map.
            if timestamp not in merged or timestamp.date() == day:
                merged[timestamp] = values

    missing = [value for value in requested if value not in merged]
    if missing:
        available = sorted(merged)
        details = []
        for value in missing:
            nearest = sorted(available, key=lambda t: (abs(t - value), t))[:2]
            details.append(
                f"{value:{GIM_TIME_FORMAT}} UTC; nearest: "
                + ", ".join(f"{t:{GIM_TIME_FORMAT}} UTC" for t in nearest)
            )
        raise ValueError("Requested GIM maps are unavailable:\n" + "\n".join(details))

    # Persist the selected source's values even if a neighbouring file was
    # previously ingested at the same timestamp.
    owned = {t: values for t, values in merged.items() if t.date() in days}
    HDF5MapStorage(paths.map_file("gim")).ingest_slices(owned, overwrite=True)
    return {value: merged[value] for value in requested}
