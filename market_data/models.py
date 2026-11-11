from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class MarketInfo:
    event_id: str
    market_id: str
    slug: str
    title: str
    condition_id: str
    outcomes: tuple[str, str]
    token_ids: tuple[str, str]
    start_ms: int
    end_ms: int
    resolution_source: str
    rules: str
    fee_rate: float | None
    liquidity: float
    volume: float
    live: bool = True
    settlement_kind: str = "unknown"
    twap_window_seconds: int | None = None
    inclusive_up: bool = True
    venue: str = "international"
    reference_symbol: str = ""
    price_to_beat: float | None = None

    def token_for(self, outcome: str) -> str:
        return self.token_ids[self.outcomes.index(outcome)]

    @property
    def settlement_supported(self) -> bool:
        return self.settlement_kind in ("chainlink_twap", "cf_benchmarks_twap", "simulated")


@dataclass(frozen=True)
class PriceTick:
    price: float
    source_timestamp_ms: int
    receive_timestamp_ms: int
    source: str
    quality: str = "observed"

    @property
    def latency_ms(self) -> int:
        return self.receive_timestamp_ms - self.source_timestamp_ms


@dataclass(frozen=True)
class MetricView:
    name: str
    value: float
    units: str
    formula: str
    inputs: tuple[tuple[str, float], ...]
    lookback: str
    source_timestamp_ms: int
    calculation_timestamp_ms: int
    data_source: str
    assumptions: str
    data_quality: str
    precision: int = 15
    model_version: str | None = None

    @classmethod
    def from_cpp(cls, trace: Any) -> "MetricView":
        return cls(
            trace.name, trace.value, trace.units, trace.formula, tuple(trace.inputs),
            trace.lookback, trace.source_timestamp_ms, trace.calculation_timestamp_ms,
            trace.data_source, trace.assumptions, trace.data_quality, trace.precision,
        )
