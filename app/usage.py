"""Usage limits: how often a user may tailor a resume or upload a file.

Counters live in memory for now, so they reset when the server restarts and are per process. Move them to a
database table before running more than one API process (see the note in README).
"""
from __future__ import annotations

import time
from collections import defaultdict, deque
from datetime import datetime, timezone


class UsageLimits:
    def __init__(self) -> None:
        self._counts: dict[tuple[str, str, str], int] = defaultdict(int)  # (user, action, period) -> count
        self._recent: dict[tuple[str, str], deque[float]] = defaultdict(deque)  # (user, action) -> timestamps

    @staticmethod
    def _period(kind: str) -> str:
        now = datetime.now(timezone.utc)
        return now.strftime("%Y-%m") if kind == "month" else now.strftime("%Y-%m-%d")

    def used(self, user_id: str, action: str, kind: str) -> int:
        return self._counts[(user_id, action, self._period(kind))]

    def remaining(self, user_id: str, action: str, kind: str, limit: int) -> int:
        return max(0, limit - self.used(user_id, action, kind))

    def record(self, user_id: str, action: str, kind: str) -> None:
        """Count one use. Call it only after the work succeeded, so failures are free."""
        self._counts[(user_id, action, self._period(kind))] += 1

    def allow_burst(self, user_id: str, action: str, per_minute: int) -> bool:
        """Sliding one-minute window. Returns False when the user is going too fast."""
        now = time.monotonic()
        window = self._recent[(user_id, action)]
        while window and now - window[0] > 60:
            window.popleft()
        if len(window) >= per_minute:
            return False
        window.append(now)
        return True
