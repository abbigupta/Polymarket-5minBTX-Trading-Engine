from __future__ import annotations

FEATURE_NAMES = (
    "baseline_probability",
    "distance_to_threshold",
    "seconds_remaining",
    "velocity",
    "acceleration",
    "annualized_volatility",
    "book_imbalance",
    "trade_flow_imbalance",
    "relative_spread",
    "displayed_liquidity",
    "price_zscore",
    "market_implied_probability",
)


def feature_vector(values: dict[str, float]) -> list[float]:
    missing = [name for name in FEATURE_NAMES if name not in values]
    if missing:
        raise ValueError("missing ML features: " + ", ".join(missing))
    return [float(values[name]) for name in FEATURE_NAMES]
