"""Download SolarMonitor coronal-hole coordinate files without processing them."""

from __future__ import annotations

import fcntl
import json
import logging
import os
import re
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from email.utils import parsedate_to_datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

import requests
from bs4 import BeautifulSoup

from app.solar.archive_request_pacer import ArchiveRequestPacer

logger = logging.getLogger(__name__)
BASE_URL = "https://solarmonitor.org/data/"


class CoronalHoleDownloader(ArchiveRequestPacer):
    """Reverse-sequential, resumable downloads; only 404/410 mean missing data.

    Use one instance at a time per output directory. By default the date range
    spans the earliest year advertised by the archive through today (UTC).
    A random long cooldown is inserted after 5-15 requests and lasts 5-30
    minutes by default.
    """

    def __init__(
        self,
        out_dir="files/solarmonitor/data",
        delay_seconds=10.0,
        long_pause_requests=(5, 15),
        long_pause_seconds=(5 * 60, 30 * 60),
    ):
        super().__init__(delay_seconds, long_pause_requests, long_pause_seconds)
        self.out_dir = Path(out_dir).resolve()
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.session = requests.Session()
        self.session.headers["User-Agent"] = (
            "Polar-lights/1.0 (scientific archive download)"
        )

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.session.close()

    @staticmethod
    def _retry_after_seconds(value):
        if not value:
            return None
        try:
            return max(0.0, float(value))
        except ValueError:
            try:
                return max(
                    0.0,
                    (parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds(),
                )
            except (ValueError, TypeError, OverflowError):
                return None

    def _get(self, url):
        """Retry transient failures; honor throttling before trying again."""
        backoff = 30.0
        for attempt in range(3):
            self.wait()
            try:
                response = self.session.get(url, timeout=(15, 90))
            except requests.RequestException:
                if attempt == 2:
                    raise
                self._pause(backoff)
                backoff = min(backoff * 2, 900.0)
                continue

            if response.status_code in (404, 410):
                return response
            if response.status_code in (403, 429):
                # Keep the current date pending and respect the server's throttle.
                wait = self._retry_after_seconds(response.headers.get("Retry-After"))
                self._pause(wait if wait is not None else backoff)
                backoff = min(backoff * 2, 900.0)
                continue
            if response.status_code >= 500:
                if attempt == 2:
                    response.raise_for_status()
                wait = self._retry_after_seconds(response.headers.get("Retry-After"))
                self._pause(wait if wait is not None else backoff)
                backoff = min(backoff * 2, 900.0)
                continue
            response.raise_for_status()
            return response
        raise RuntimeError(f"Temporary request failure after retries: {url}")

    def _log_error(self, day, url, exc):
        line = f"{datetime.now(UTC).isoformat()}\t{day}\t{url}\t{type(exc).__name__}: {exc}\n"
        try:
            handler = RotatingFileHandler(
                self.out_dir / "errors.log", maxBytes=5_000_000,
                backupCount=3, encoding="utf-8",
            )
            try:
                handler.emit(logging.makeLogRecord({"msg": line.rstrip("\n"), "levelno": logging.ERROR, "levelname": "ERROR"}))
            finally:
                handler.close()
        except OSError:
            logger.exception(
                "Could not write errors.log; original error: %s", line.rstrip()
            )
        logger.warning("Skipping %s after error: %s", day, exc)

    def _write_missing(self, missing):
        path = self.out_dir / "missing.txt"
        temporary = path.with_suffix(".txt.part")
        with temporary.open("w", encoding="utf-8") as stream:
            stream.write("".join(f"{day}\n" for day in sorted(missing)))
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
        self._sync_directory(self.out_dir)

    @staticmethod
    def _sync_directory(path):
        directory_fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)

    @contextmanager
    def _directory_lock(self):
        """Keep a single writer for the files and progress in this directory."""
        path = self.out_dir / ".download.lock"
        with path.open("a+") as stream:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RuntimeError(f"Another download is running in {self.out_dir}") from exc
            try:
                yield
            finally:
                fcntl.flock(stream, fcntl.LOCK_UN)

    def _load_checkpoint(self):
        path = self.out_dir / "checkpoint.json"
        if not path.exists():
            logger.info("No checkpoint found; checking existing files and missing.txt")
            return {"version": 1, "completed": {}, "pending": {}}
        state = json.loads(path.read_text(encoding="utf-8"))
        if (state.get("version") != 1 or not isinstance(state.get("completed"), dict)
                or not isinstance(state.get("pending"), dict)):
            raise ValueError(f"Invalid checkpoint: {path}")
        logger.info("Restored checkpoint: %d completed, %d pending dates",
                    len(state["completed"]), len(state["pending"]))
        return state

    def _save_checkpoint(self, state):
        path = self.out_dir / "checkpoint.json"
        temporary = path.with_suffix(".json.part")
        with temporary.open("w", encoding="utf-8") as stream:
            json.dump(state, stream, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
        self._sync_directory(self.out_dir)

    @staticmethod
    def _valid_file(path):
        if not path.is_file() or not path.stat().st_size:
            return False
        with path.open("rb") as stream:
            head = stream.read(1024).lstrip().lower()
        return b"<html" not in head and b"<!doctype html" not in head

    def download(self, start=None, end=None):
        """Download an inclusive range and continue past individual bad dates.

        Missing (404/410) dates go to missing.txt. Other per-date errors remain
        pending in checkpoint.json and are retried on the next invocation.
        """
        with self._directory_lock():
            return self._download_locked(start, end)

    def _download_locked(self, start, end):
        end = date.fromisoformat(end) if isinstance(end, str) else end
        end = end or datetime.now(UTC).date()
        start = date.fromisoformat(start) if isinstance(start, str) else start
        missing_path = self.out_dir / "missing.txt"
        missing = (
            set(missing_path.read_text(encoding="utf-8").splitlines())
            if missing_path.exists()
            else set()
        )
        state = self._load_checkpoint()
        self._write_missing(missing)
        stats = {"downloaded": 0, "cached": 0, "missing": 0, "errors": 0}

        # Archive-index failures are retried indefinitely with capped backoff.
        if start is None:
            backoff = 30.0
            while True:
                try:
                    response = self._get(BASE_URL)
                    years = [
                        int(a.get_text(strip=True))
                        for a in BeautifulSoup(
                            response.content, "html.parser"
                        ).find_all("a")
                        if re.fullmatch(r"\d{4}", a.get_text(strip=True))
                    ]
                    if not years:
                        raise ValueError("No archive years found in SolarMonitor index")
                except Exception as exc:  # noqa: BLE001 -- keep the archive run alive on any per-request failure
                    self._log_error("archive-index", BASE_URL, exc)
                    if state.get("archive_start"):
                        start = date.fromisoformat(state["archive_start"])
                        logger.warning("Using saved archive start %s while index is unavailable", start)
                        break
                    self._pause(backoff)
                    backoff = min(backoff * 2, 900.0)
                else:
                    start = date(min(years), 1, 1)
                    state["archive_start"] = start.isoformat()
                    self._save_checkpoint(state)
                    break

        if start > end:
            raise ValueError("start must be <= end")
        logger.info(
            "SolarMonitor download: %s through %s (latest first) -> %s",
            start,
            end,
            self.out_dir,
        )
        resumed = 0
        day = end
        while day >= start:
            relative = f"{day:%Y/%m/%d}/meta/arm_ch_location_{day:%Y%m%d}.txt"
            url = BASE_URL + relative
            target = self.out_dir / relative
            key = day.isoformat()
            previous = state["completed"].get(key)
            if (previous == "file" and self._valid_file(target)) or (
                previous == "missing" and key in missing and not self._valid_file(target)
            ):
                resumed += 1
                day -= timedelta(days=1)
                continue
            logger.info("Processing: %s", key)
            status = None
            try:
                if self._valid_file(target):
                    stats["cached"] += 1
                    status = "file"
                    logger.info("Cached: %s", target)
                    if key in missing:
                        missing.remove(key)
                        self._write_missing(missing)
                elif key in missing:
                    stats["missing"] += 1
                    status = "missing"
                    logger.info("Known missing: %s", key)
                else:
                    response = self._get(url)
                    if response.status_code in (404, 410):
                        missing.add(key)
                        self._write_missing(missing)
                        stats["missing"] += 1
                        status = "missing"
                        logger.info("Missing: %s", key)
                    else:
                        body = response.content
                        if (
                            not body.strip()
                            or b"<html" in body[:1024].lower()
                            or b"<!doctype html" in body[:1024].lower()
                        ):
                            raise ValueError(
                                f"Empty response or HTML instead of coordinates: {url}"
                            )
                        target.parent.mkdir(parents=True, exist_ok=True)
                        temporary = target.with_suffix(target.suffix + ".part")
                        with temporary.open("wb") as stream:
                            stream.write(body)
                            stream.flush()
                            os.fsync(stream.fileno())
                        temporary.replace(target)
                        self._sync_directory(target.parent)
                        missing.discard(key)
                        self._write_missing(missing)
                        stats["downloaded"] += 1
                        status = "file"
                        logger.info("Saved: %s", target)
            except Exception as exc:  # noqa: BLE001 -- keep the archive run alive on any per-request failure
                stats["errors"] += 1
                self._log_error(key, url, exc)
                state["pending"][key] = f"{type(exc).__name__}: {exc}"
                state["completed"].pop(key, None)
                logger.warning("Temporary error pending retry: %s", key)
            else:
                state["completed"][key] = status
                state["pending"].pop(key, None)
            self._save_checkpoint(state)
            logger.info("Checkpoint saved through %s", key)
            day -= timedelta(days=1)

        pending_in_range = sum(
            start <= date.fromisoformat(key) <= end for key in state["pending"]
        )
        logger.info("Range finished: %s pending dates; %s", pending_in_range, stats)
        logger.info("Skipped %d dates already recorded in checkpoint", resumed)
        return {
            **stats,
            "resumed": resumed,
            "pending": pending_in_range,
            "checkpoint_file": str(self.out_dir / "checkpoint.json"),
            "directory": str(self.out_dir),
            "missing_file": str(missing_path),
            "errors_file": str(self.out_dir / "errors.log"),
        }
