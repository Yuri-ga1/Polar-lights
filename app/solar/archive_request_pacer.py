"""Shared conservative pacing for sequential scientific archive requests."""

import logging
import random
import time

logger = logging.getLogger(__name__)


class ArchiveRequestPacer:
    def __init__(
        self,
        delay_seconds=10.0,
        long_pause_requests=(5, 15),
        long_pause_seconds=(5 * 60, 30 * 60),
    ):
        if delay_seconds < 10:
            raise ValueError("Use a delay of at least 10 seconds")
        if (
            len(long_pause_requests) != 2
            or long_pause_requests[0] < 1
            or long_pause_requests[0] > long_pause_requests[1]
        ):
            raise ValueError(
                "long_pause_requests must be an increasing pair of positive integers"
            )
        if (
            len(long_pause_seconds) != 2
            or long_pause_seconds[0] <= 0
            or long_pause_seconds[0] > long_pause_seconds[1]
        ):
            raise ValueError(
                "long_pause_seconds must be an increasing pair of positive numbers"
            )
        self.delay = delay_seconds
        self.long_pause_requests = tuple(long_pause_requests)
        self.long_pause_seconds = tuple(long_pause_seconds)
        self._requests_since_long_pause = 0
        self._next_long_pause_after = self._random_long_pause_request_count()
        self._last_request = None
        self.context = ""

    def _pause(self, seconds):
        # Deliberately unbounded for server throttling: never hammer the host.
        time.sleep(max(0.0, seconds))
        self._last_request = time.monotonic()

    def _random_long_pause_request_count(self):
        return random.randint(*self.long_pause_requests)

    def _maybe_long_pause(self):
        if self._requests_since_long_pause < self._next_long_pause_after:
            return
        seconds = random.uniform(*self.long_pause_seconds)
        logger.info(
            "Пауза после %d запросов: %.1f мин%s",
            self._requests_since_long_pause,
            seconds / 60,
            f" | {self.context}" if self.context else "",
        )
        self._pause(seconds)
        self._requests_since_long_pause = 0
        self._next_long_pause_after = self._random_long_pause_request_count()

    def wait(self):
        """Account for every request, including retries, before sending it."""
        self._maybe_long_pause()
        if self._last_request is not None:
            wait = self.delay + random.uniform(0, self.delay / 2)
            self._pause(max(0.0, wait - (time.monotonic() - self._last_request)))
        self._requests_since_long_pause += 1
        self._last_request = time.monotonic()
