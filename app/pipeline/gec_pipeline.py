from __future__ import annotations

import pandas as pd

from app.logging_config import get_logger, logged_stage
from app.pipeline.datetime_range import validate_datetime_range
from app.simurg.gec_cache import (
    GEC_FREQUENCIES,
    GEC_NORMALIZATIONS,
    read_gec_cache,
    write_checked_years,
)
from app.simurg.gec_downloader import GecDownloader
from app.simurg.gec_processor import GecProcessor
from app.storage.data_paths import DataPaths
from app.storage.raw_retention import raw_operation
from app.storage.timeseries import utc

logger = get_logger(__name__)


@logged_stage("processing", entry=True)
def prepare_gec_data_range(
    start_datetime: str,
    end_datetime: str,
    sources: list[str],
    normalization: str = "gec_tec",
    download_dir: str = "files",
    *,
    refresh: bool = False,
    refresh_current_year: bool = True,
    timeout: float = 60,
    cache_only: bool = False,
) -> pd.DataFrame | None:
    """Return datetime plus one column per source, without filling missing GEC.

    Cache complete yearly responses (the smallest API unit) in one CSV per
    normalization. Successful queries are recorded per source in cache metadata.
    Current-year data is refreshed by default; disable refresh_current_year
    for offline cache reads.
    cache_only returns None when acquisition or refresh would be required.
    """
    start, end = validate_datetime_range(
        utc(start_datetime).tz_localize(None), utc(end_datetime).tz_localize(None)
    )
    paths = DataPaths.from_root(download_dir)
    raw = paths.raw_source("gec")
    downloader = GecDownloader(raw, sources, normalization, timeout=timeout)
    processor = GecProcessor(raw)
    sources = downloader.sources
    with raw_operation(raw) as operation:
        store, metadata_path, frame, checked_years = read_gec_cache(
            paths, normalization, operation
        )
        for year in range(start.year, end.year + 1):
            refresh_year = refresh or (
                refresh_current_year and year == pd.Timestamp.now(tz="UTC").year
            )
            needed = [
                source
                for source in sources
                if refresh_year or year not in checked_years.get(source, ())
            ]
            logger.info(
                "GEC processed cache inspected",
                extra={
                    "event": "cache_miss" if needed else "cache_hit",
                    "context": {
                        "year": year,
                        "sources": needed,
                        "normalization": normalization,
                    },
                },
            )
            if not needed:
                continue
            if cache_only:
                return None
            acquisition = GecDownloader(raw, needed, normalization, timeout=timeout)
            path = acquisition.download(year, year, refresh=True)
            rows = processor.load(path, needed)
            if not (rows.index.year == year).all():
                raise ValueError(
                    "SIMuRG returned timestamps outside the requested year"
                )
            frame = store.merge(rows)
            operation.verify_frame(store.path, rows)
            for source in needed:
                checked_years.setdefault(source, set()).add(year)
            write_checked_years(metadata_path, checked_years)
        result = frame.loc[utc(start) : utc(end)].reindex(columns=sources).reset_index()
        result.attrs.update(
            normalization=normalization,
            sources=sources,
            frequency_policies={s: GEC_FREQUENCIES[s] for s in sources if s in GEC_FREQUENCIES},
        )
        if normalization in GEC_NORMALIZATIONS:
            result.attrs["units"] = GEC_NORMALIZATIONS[normalization]
        return result
