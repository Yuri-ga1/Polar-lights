"""Save only one AIA 193 FITS beside each coronal-hole boundary file."""

from __future__ import annotations

import logging
import math
import os
import re
import shutil
from datetime import UTC, datetime
from itertools import islice
from pathlib import Path
from tempfile import TemporaryDirectory

from astropy.io import fits

from app.pipeline.solar_disk_pipeline import SolarDiskConfig, prepare_solar_disk
from app.solar.archive_request_pacer import ArchiveRequestPacer
from app.solar.jsoc_transport import DRMSClient
from app.solar.sdo import JSOCSettings, SDOProduct, drms_time
from app.storage.sdo_storage import sha256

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
    """Yield files immediately, visiting newer date directories first."""
    for folder, directories, filenames in os.walk(directory):
        directories.sort(reverse=True)
        for name in sorted(filenames, reverse=True):
            if name.startswith("arm_ch_location_") and name.endswith(".txt"):
                yield Path(folder) / name


class CoronalHoleAIADownloader:
    def __init__(self, root="files", *, tolerance_seconds=60, provider=None):
        if not math.isfinite(tolerance_seconds) or tolerance_seconds <= 0:
            raise ValueError("tolerance_seconds must be finite and positive")
        self.root = Path(root).resolve()
        self.tolerance = tolerance_seconds
        self.provider = provider
        self.client = None
        self._runtime = None
        self._pacer = ArchiveRequestPacer()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        try:
            if self.client is not None:
                self.client.close()
        finally:
            if self._runtime is not None:
                self._runtime.cleanup()

    def _get_fits(self, target, email):
        if self.provider is not None:
            return self.provider.get_fits(
                target, email=email, tolerance_seconds=self.tolerance
            )
        if self.client is None:
            # Working files stay in the runtime's temporary storage, never on Drive.
            self._runtime = TemporaryDirectory(prefix="polar-aia-")
            settings = JSOCSettings(
                search_window_seconds=self.tolerance, keep_fits=True, quick=False
            )
            self.client = DRMSClient(settings, request_pacer=self._pacer)
            self._settings = settings
        config = SolarDiskConfig(
            requested_time=target,
            provider="jsoc",
            jsoc_email=email,
            sdo_product=AIA193,
            jsoc=self._settings,
            download_base_dir=self._runtime.name,
            max_time_delta_minutes=self.tolerance / 60,
            annotate_active_regions=False,
            save=False,
        )
        return prepare_solar_disk(config, fits_only=True, client=self.client)

    def download(self, *, email=None, data_dir=None, dry_run=False, limit=None):
        """One streaming pass; write only final FITS alongside existing boundaries."""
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
        logger.info("Папка с границами КД: %s", data_dir)
        found = False
        paths = boundary_files(data_dir)
        for source in islice(paths, limit) if limit else paths:
            found = True
            try:
                target = boundary_time(source)
                destination = source.with_name(
                    f"aia_lev1_{target:%Y%m%d_%H%M%S}_0193.fits"
                )
                logger.info(
                    "Границы КД: %s | время: %s UTC",
                    source,
                    target.strftime("%Y-%m-%d %H:%M:%S"),
                )
                if self._cached(destination, target):
                    stats["cached"] += 1
                    logger.info("Уже скачан, пропускаем: %s", destination)
                    continue
                if dry_run:
                    stats["planned"] += 1
                    logger.info("Будет сохранён: %s", destination)
                    continue
                self._pacer.context = (
                    f"{target:%Y-%m-%d %H:%M:%S} UTC | {destination.name}"
                )
                logger.info(
                    "Запрашиваем AIA 193 за %s UTC. Результат будет здесь: %s",
                    target.strftime("%Y-%m-%d %H:%M:%S"),
                    destination,
                )
                raw, provenance = self._get_fits(target, email)
                raw = Path(raw)
                actual = datetime.fromisoformat(provenance["record_time_utc"])
                delta = (actual - target).total_seconds()
                if abs(delta) > self.tolerance:
                    raise ValueError("Provider returned a frame outside tolerance")
                self._copy_fits(raw, destination)
                # The final FITS is the only persistent result.
                if self._runtime is not None and raw.is_relative_to(
                    Path(self._runtime.name)
                ):
                    raw.unlink()
                stats["downloaded"] += 1
                logger.info(
                    "СОХРАНЁН: %s | %.1f МиБ | кадр: %s UTC | отклонение: %+.3f с",
                    destination,
                    destination.stat().st_size / 1024**2,
                    actual.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S.%f"),
                    delta,
                )
            except Exception:  # Keep processing other dates after a failed acquisition.
                stats["errors"] += 1
                logger.exception("AIA НЕ СОХРАНЁН для %s", source)
        if not found:
            logger.warning("Файлы arm_ch_location_*.txt не найдены в %s", data_dir)
        return stats

    @staticmethod
    def _copy_fits(source, destination):
        # Transfer to the final name: do not create sidecars or new folders on Drive.
        try:
            shutil.copyfile(source, destination)
            if sha256(destination) != sha256(source):
                raise OSError("Saved FITS differs from the validated download")
        except BaseException:
            destination.unlink(missing_ok=True)
            raise

    def _cached(self, path, target):
        """Inspect the existing FITS header; no JSON, full image read, or HTTP."""
        try:
            size = path.stat().st_size
            if size < 2880 or size % 2880:
                return False
            with fits.open(path, memmap=True) as hdus:
                for hdu in hdus:
                    header = hdus[0].header.copy()
                    header.update(hdu.header)
                    if (
                        header.get("NAXIS") != 2
                        or min(header.get("NAXIS1", 0), header.get("NAXIS2", 0)) <= 0
                    ):
                        continue
                    info = hdu.fileinfo()
                    if info is None or size < info["datLoc"] + info["datSpan"]:
                        return False
                    if (
                        not str(header.get("INSTRUME", "")).lower().startswith("aia")
                        or float(header.get("WAVELNTH", -1)) != 193
                        or int(header.get("QUALITY", -1)) & AIA193.quality_mask
                    ):
                        return False
                    actual = drms_time(
                        header.get("T_OBS") or header["DATE-OBS"]
                    ).utc.to_datetime(timezone=UTC)
                    return abs((actual - target).total_seconds()) <= self.tolerance
        except (OSError, ValueError, KeyError, TypeError):
            return False
        return False
