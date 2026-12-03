"""Acquire one nearby AIA 193 FITS for each local coronal-hole boundary file."""

from __future__ import annotations

import json
import logging
import math
import os
import re
import shutil
from datetime import UTC, datetime
from itertools import islice
from pathlib import Path

from filelock import FileLock

from app.solar.archive_request_pacer import ArchiveRequestPacer
from app.solar.jsoc_index import JSOCIndex
from app.solar.jsoc_provider import JSOCProvider
from app.solar.jsoc_transport import DRMSClient
from app.solar.sdo import JSOCSettings, SDOProduct
from app.storage.atomic import publish
from app.storage.data_paths import DataPaths
from app.storage.raw_retention import raw_lock
from app.storage.sdo_storage import read_scientific_fits, sha256

logger = logging.getLogger(__name__)
AIA193 = SDOProduct(
    instrument="aia",
    series="aia.lev1_euv_12s",
    segment="image",
    channel="193",
    selectors="[193]",
)


def boundary_time(path):
    """Use the observation's UTC clock, never the directory or filename date."""
    with Path(path).open(encoding="utf-8") as stream:
        for line in stream:
            match = re.fullmatch(r"\s*Date\(utime\):\s*(\d{8}_\d{6})\s*", line)
            if match:
                return datetime.strptime(match[1], "%Y%m%d_%H%M%S").replace(tzinfo=UTC)
    raise ValueError(f"Missing Date(utime) in {path}")


def boundary_files(directory):
    """Yield files as encountered, visiting newer date directories first."""
    for folder, directories, filenames in os.walk(directory):
        directories.sort(reverse=True)
        for name in sorted(filenames, reverse=True):
            if name.startswith("arm_ch_location_") and name.endswith(".txt"):
                yield Path(folder) / name


class CoronalHoleAIADownloader:
    def __init__(
        self,
        root="files",
        *,
        tolerance_seconds=60,
        provider=None,
        output_dir=None,
        index_snapshot=None,
        keep_raw=True,
        legacy_output_dir=None,
    ):
        if not math.isfinite(tolerance_seconds) or tolerance_seconds <= 0:
            raise ValueError("tolerance_seconds must be finite and positive")
        self.root = Path(root).resolve()
        self.tolerance = tolerance_seconds
        self.provider = provider
        self.client = None
        self.output_dir = Path(output_dir).resolve() if output_dir else None
        self.index_snapshot = index_snapshot
        self.keep_raw = keep_raw
        self.legacy_output_dir = (
            Path(legacy_output_dir).resolve() if legacy_output_dir else None
        )

    def __enter__(self):
        return self

    def __exit__(self, *args):
        if self.client is not None:
            self.client.close()

    def _provider(self):
        if self.provider is None:
            settings = JSOCSettings(
                search_window_seconds=self.tolerance, keep_fits=True
            )
            index = JSOCIndex(
                DataPaths.from_root(self.root), snapshot_path=self.index_snapshot
            )
            self.client = DRMSClient(settings, request_pacer=ArchiveRequestPacer())
            self.provider = JSOCProvider(
                self.root,
                product=AIA193,
                settings=settings,
                client=self.client,
                index=index,
            )
        return self.provider

    def download(self, *, email=None, data_dir=None, dry_run=False, limit=None):
        """Process each boundary immediately, without an archive-wide prescan."""
        data_dir = Path(data_dir).resolve() if data_dir else self.root
        if not data_dir.is_dir():
            raise ValueError(f"Data directory does not exist: {data_dir}")
        if limit is not None and limit < 1:
            raise ValueError("limit must be positive")
        if not dry_run and (not email or "@" not in email):
            raise ValueError(
                "Provide a registered JSOC email via --email or JSOC_EMAIL"
            )
        stats = {"downloaded": 0, "cached": 0, "planned": 0, "errors": 0}
        # The provider additionally coordinates product/export/raw access with other callers.
        self.root.mkdir(parents=True, exist_ok=True)
        with FileLock(str(self.root / ".coronal-hole-aia.lock"), timeout=0):
            paths = boundary_files(data_dir)
            for source in islice(paths, limit) if limit else paths:
                try:
                    target = boundary_time(source)
                    destination_dir = source.parent
                    if self.output_dir is not None:
                        destination_dir = (
                            self.output_dir / source.relative_to(data_dir).parent
                        )
                    destination = (
                        destination_dir / f"aia_lev1_{target:%Y%m%d_%H%M%S}_0193.fits"
                    )
                    metadata = destination.with_suffix(".json")
                    if self._cached(destination, metadata, target):
                        stats["cached"] += 1
                        logger.info("Cached: %s", destination)
                        continue
                    legacy = self._legacy_file(source, data_dir, destination, target)
                    if legacy and not dry_run:
                        self._copy_fits(legacy, destination)
                        payload = json.loads(
                            legacy.with_suffix(".json").read_text(encoding="utf-8")
                        )
                        payload["boundary_file"] = str(source)
                        self._write_metadata(metadata, payload)
                        stats["cached"] += 1
                        logger.info("Reused local FITS: %s -> %s", legacy, destination)
                        continue
                    if dry_run:
                        stats["planned"] += 1
                        logger.info(
                            "Plan: %s UTC ±%gs -> %s",
                            target,
                            self.tolerance,
                            destination,
                        )
                        if legacy:
                            logger.info(
                                "Will reuse existing FITS without JSOC: %s", legacy
                            )
                        continue
                    raw, provenance = self._provider().get_fits(
                        target,
                        email=email,
                        tolerance_seconds=self.tolerance,
                    )
                    actual = datetime.fromisoformat(provenance["record_time_utc"])
                    delta = (actual - target).total_seconds()
                    if abs(delta) > self.tolerance:
                        raise ValueError("Provider returned a frame outside tolerance")
                    checksum = self._copy_fits(raw, destination)
                    payload = {
                        **provenance,
                        "boundary_file": str(source),
                        "requested_time_utc": target.isoformat(),
                        "delta_seconds": delta,
                        "product": AIA193.key,
                        "sha256": checksum,
                    }
                    self._write_metadata(metadata, payload)
                    if not self.keep_raw:
                        with raw_lock(raw.parent, timeout=2100):
                            if raw.is_file() and sha256(raw) == checksum:
                                raw.unlink()
                    stats["downloaded"] += 1
                    logger.info(
                        "Saved: %s (actual %s, delta %+.3fs)",
                        destination,
                        actual,
                        delta,
                    )
                except (
                    Exception
                ):  # Continue with other files; retry this one on the next run.
                    stats["errors"] += 1
                    logger.exception(
                        "AIA acquisition failed for %s; retry on next run", source
                    )
        return stats

    def _legacy_file(self, source, data_dir, destination, target):
        candidates = [source.parent.parent / "aia" / destination.name]
        for root in (self.legacy_output_dir, self.output_dir):
            if root is not None:
                candidates.append(
                    root
                    / source.relative_to(data_dir).parent.parent
                    / "aia"
                    / destination.name
                )
        for path in candidates:
            if path != destination and self._cached(
                path, path.with_suffix(".json"), target
            ):
                return path
        return None

    @staticmethod
    def _copy_fits(source, destination):
        destination.parent.mkdir(parents=True, exist_ok=True)
        partial = destination.with_suffix(".fits.part")
        try:
            partial.unlink(missing_ok=True)
            try:
                os.link(source, partial)
            except OSError:
                shutil.copyfile(source, partial)
            checksum = sha256(source)
            if sha256(partial) != checksum:
                raise OSError("Saved FITS differs from the validated download")
            publish(partial, destination)
            return checksum
        finally:
            partial.unlink(missing_ok=True)

    def _cached(self, path, metadata, target):
        if path.is_file() and not metadata.exists():
            return self._recover_fits(path, metadata, target)
        try:
            saved = json.loads(metadata.read_text(encoding="utf-8"))
            actual = datetime.fromisoformat(saved["record_time_utc"])
            return (
                saved["product"] == AIA193.key
                and saved["requested_time_utc"] == target.isoformat()
                and abs((actual - target).total_seconds()) <= self.tolerance
                and path.is_file()
                and sha256(path) == saved["sha256"]
            )
        except (OSError, ValueError, KeyError, TypeError):
            return False

    @staticmethod
    def _write_metadata(path, payload):
        temporary = path.with_suffix(".json.part")
        temporary.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        publish(temporary, path)

    def _recover_fits(self, path, metadata, target):
        """Recover a completed copy after a crash before its JSON was published."""
        try:
            solar_map, _ = read_scientific_fits(path)
            actual = solar_map.reference_date.utc.to_datetime(timezone=UTC)
            if (
                not str(solar_map.meta.get("instrume", "")).lower().startswith("aia")
                or float(solar_map.meta.get("wavelnth", -1)) != 193
                or int(solar_map.meta.get("quality", -1)) & AIA193.quality_mask
                or abs((actual - target).total_seconds()) > self.tolerance
            ):
                return False
            payload = {
                "recovered_local": True,
                "product": AIA193.key,
                "requested_time_utc": target.isoformat(),
                "record_time_utc": actual.isoformat(),
                "delta_seconds": (actual - target).total_seconds(),
                "sha256": sha256(path),
            }
        except (OSError, ValueError, KeyError, TypeError):
            return False
        self._write_metadata(metadata, payload)
        logger.info("Recovered existing FITS without JSOC requests: %s", path)
        return True
