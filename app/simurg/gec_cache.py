"""Processed GEC archives shared by notebooks and the backend."""

import json
from pathlib import Path
from shutil import copyfileobj
from tempfile import NamedTemporaryFile
from uuid import uuid4

from app.storage.atomic import publish
from app.storage.data_paths import DataPaths
from app.storage.timeseries import FrequencyPolicy, TimeSeriesStorage

GEC_NORMALIZATIONS = {"gec_tec": "TECU", "gec_0": "GECu", "gec_450": "GECu"}
GEC_FREQUENCIES = {
    "igsg": FrequencyPolicy(7200),
    "codg": FrequencyPolicy(3600),
    "uhrg": FrequencyPolicy(3600),
    "uqrg": FrequencyPolicy(900),
}


def gec_data_path(paths: DataPaths, normalization: str) -> Path:
    if not normalization.startswith("gec_"):
        raise ValueError(f"Invalid GEC normalization: {normalization!r}")
    return paths.processed_file(normalization)


def read_checked_years(path: Path) -> dict[str, set[int]]:
    try:
        metadata = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}
    checked = metadata.get("checked_years") if isinstance(metadata, dict) else None
    if not isinstance(checked, dict):
        return {}
    return {
        source: {year for year in years if type(year) is int}
        for source, years in checked.items()
        if isinstance(years, list)
    }


def write_checked_years(path: Path, checked: dict[str, set[int]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    )
    temporary_path = Path(temporary.name)
    try:
        metadata = {
            "checked_years": {source: sorted(years) for source, years in checked.items()}
        }
        with temporary:
            json.dump(metadata, temporary, indent=2, sort_keys=True)
            temporary.write("\n")
        publish(temporary_path, path)
    finally:
        temporary_path.unlink(missing_ok=True)


def archive_legacy_source(path: Path, backup_dir: Path) -> None:
    """Keep the original file outside the active processed archive."""
    backup_dir.mkdir(parents=True, exist_ok=True)
    backup_path = backup_dir / path.name
    if backup_path.exists():
        backup_path = backup_dir / f"{path.stem}_{uuid4().hex}.csv"
    # Processed data and cache can be on separate mounts.
    temporary = NamedTemporaryFile(dir=backup_dir, delete=False)
    temporary_path = Path(temporary.name)
    try:
        with temporary, path.open("rb") as original:
            copyfileobj(original, temporary)
        publish(temporary_path, backup_path)
        path.unlink()
    finally:
        temporary_path.unlink(missing_ok=True)


def read_gec_cache(paths: DataPaths, normalization: str, operation):
    """Read or migrate a cache under the caller's GEC acquisition lock."""
    store = TimeSeriesStorage(gec_data_path(paths, normalization))
    metadata_path = paths.cache / "gec" / f"{normalization}.json"
    frame = store.read()
    checked = {
        source: years
        for source, years in read_checked_years(metadata_path).items()
        if source in frame
    }
    legacy_dir = paths.processed / "gec" / normalization
    for path in sorted(legacy_dir.glob("*.csv")):
        source = path.stem
        legacy = TimeSeriesStorage(path).read()
        if source not in legacy or legacy.empty:
            continue
        values = legacy[[source]]
        # A newer value in the shared archive takes precedence over a legacy one.
        cached_values = frame.reindex(index=values.index, columns=[source])
        expected = cached_values.combine_first(values)
        frame = store.merge(values, overwrite=False)
        operation.verify_frame(store.path, expected)
        if "__checked_year" in legacy:
            checked.setdefault(source, set()).update(
                legacy["__checked_year"].dropna().astype(int)
            )
        write_checked_years(metadata_path, checked)
        archive_legacy_source(path, paths.cache / "gec" / "legacy" / normalization)
    return store, metadata_path, frame, checked
