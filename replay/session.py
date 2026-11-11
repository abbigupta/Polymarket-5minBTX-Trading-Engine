from __future__ import annotations

import bisect
import time
from typing import Any

from storage import Database


class ReplaySession:
    def __init__(self, database: Database, market_id: str) -> None:
        self.rows = database.replay_rows(market_id)
        if not self.rows:
            raise ValueError("market has no recorded replay data")
        self.timestamps = [row["timestamp_ms"] for row in self.rows]
        self.index = 0
        self.speed = 1.0
        self.playing = False
        self.anchor_wall = time.monotonic()
        self.anchor_market = self.timestamps[0]

    def play(self) -> None:
        self.playing = True
        self.anchor_wall = time.monotonic()
        self.anchor_market = self.timestamps[self.index]

    def pause(self) -> None:
        self.playing = False

    def set_speed(self, speed: float) -> None:
        if speed <= 0:
            raise ValueError("speed must be positive")
        self.speed = speed
        if self.playing:
            self.play()

    def seek(self, timestamp_ms: int) -> None:
        self.index = min(bisect.bisect_left(self.timestamps, timestamp_ms), len(self.rows) - 1)
        if self.playing:
            self.play()

    def rewind(self) -> None:
        self.index = 0
        self.pause()

    def poll(self) -> list[dict[str, Any]]:
        if not self.playing or self.index >= len(self.rows):
            return []
        target = self.anchor_market + (time.monotonic() - self.anchor_wall) * 1000 * self.speed
        end = bisect.bisect_right(self.timestamps, target, lo=self.index)
        events = self.rows[self.index:end]
        self.index = end
        if self.index >= len(self.rows):
            self.playing = False
        return events
