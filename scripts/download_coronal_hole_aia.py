"""Download one JSOC AIA 193 FITS near each local coronal-hole observation."""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.solar.coronal_hole_aia_downloader import CoronalHoleAIADownloader

logger = logging.getLogger(__name__)


def _stop(signum, _frame):
    raise KeyboardInterrupt(f"Received signal {signum}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        type=Path,
        default=ROOT / "files",
        help="Root directory containing boundary files",
    )
    parser.add_argument(
        "--data-dir", type=Path, help="Recursively scan this directory (default: root)"
    )
    parser.add_argument(
        "--email",
        default=os.environ.get("JSOC_EMAIL"),
        help="Registered JSOC email (or JSOC_EMAIL)",
    )
    parser.add_argument("--tolerance-seconds", type=float, default=60)
    parser.add_argument(
        "--dry-run", action="store_true", help="List observations without JSOC requests"
    )
    parser.add_argument(
        "--limit", type=int, help="Process at most this many boundary files"
    )
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stdout,
    )
    signal.signal(signal.SIGTERM, _stop)
    try:
        with CoronalHoleAIADownloader(
            args.root, tolerance_seconds=args.tolerance_seconds
        ) as downloader:
            stats = downloader.download(
                email=args.email,
                data_dir=args.data_dir,
                dry_run=args.dry_run,
                limit=args.limit,
            )
    except KeyboardInterrupt:
        logger.info("Stopped; existing FITS will be skipped on restart")
        return 130
    except Exception:
        logger.exception("Download failed")
        return 1
    logger.info("Finished: %s", stats)
    return 1 if stats["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
