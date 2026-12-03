"""Run the SolarMonitor coronal-hole download outside a notebook."""

from __future__ import annotations

import argparse
import logging
import signal
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.solar.coronal_hole_downloader import CoronalHoleDownloader

logger = logging.getLogger(__name__)

CH_START = None
CH_END = "2024-01-07"
CH_LONG_PAUSE_REQUESTS = (5, 15)
CH_LONG_PAUSE_SECONDS = (5 * 60, 30 * 60)
DELAY_SECONDS = 10
DATA_DIR = ROOT / "files" / "solarmonitor" / "data"


def _stop(signum, _frame):
    raise KeyboardInterrupt(f"Received signal {signum}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", default=CH_START, help="First date, YYYY-MM-DD (default: archive start)")
    parser.add_argument("--end", default=CH_END, help="Last date, YYYY-MM-DD")
    parser.add_argument("--data-dir", type=Path, default=DATA_DIR)
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stdout,
    )
    signal.signal(signal.SIGTERM, _stop)
    try:
        with CoronalHoleDownloader(
            args.data_dir,
            delay_seconds=DELAY_SECONDS,
            long_pause_requests=CH_LONG_PAUSE_REQUESTS,
            long_pause_seconds=CH_LONG_PAUSE_SECONDS,
        ) as downloader:
            result = downloader.download(start=args.start, end=args.end)
    except KeyboardInterrupt as exc:
        logger.info("Download stopped: %s. Saved checkpoint will be used on resume.", exc)
        return 0
    except Exception:
        logger.exception("Download failed; systemd can restart it from checkpoint")
        return 1
    if result["pending"]:
        logger.warning("%d temporary failures remain; retry after cooldown", result["pending"])
        return 1
    logger.info("Archive range complete: %s", result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
