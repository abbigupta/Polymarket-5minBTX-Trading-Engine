from market_data.candles import build_candles


def test_candle_aggregation() -> None:
    candles = build_candles(((0, 100), (1_000, 102), (4_000, 99), (5_000, 101)), 5_000)
    assert len(candles) == 2
    assert (candles[0].open, candles[0].high, candles[0].low, candles[0].close) == (100, 102, 99, 99)
