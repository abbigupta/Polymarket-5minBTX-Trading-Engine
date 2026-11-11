from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Candle:
    start_ms: int
    open: float
    high: float
    low: float
    close: float


def build_candles(points: tuple[tuple[int, float], ...], interval_ms: int = 5_000) -> list[Candle]:
    if interval_ms <= 0:
        raise ValueError("interval must be positive")
    candles: list[Candle] = []
    current_start = -1
    values: list[float] = []
    for timestamp_ms, price in points:
        start = timestamp_ms // interval_ms * interval_ms
        if current_start >= 0 and start != current_start:
            candles.append(Candle(current_start, values[0], max(values), min(values), values[-1]))
            values = []
        current_start = start
        values.append(price)
    if values:
        candles.append(Candle(current_start, values[0], max(values), min(values), values[-1]))
    return candles
