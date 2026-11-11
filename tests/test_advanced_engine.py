import math

import btc_quant_core as core
import pytest


def test_order_book_execution_and_analytics() -> None:
    book = core.OrderBook()
    book.set_snapshot(
        [core.Level(0.50, 10), core.Level(0.49, 20)],
        [core.Level(0.52, 5), core.Level(0.53, 10)],
        1_000,
    )
    snapshot = book.snapshot()
    assert snapshot.best_bid == 0.50
    assert snapshot.best_ask == 0.52
    assert snapshot.imbalance == pytest.approx(1 / 3)
    execution = book.estimate_execution(True, 10)
    assert execution.complete
    assert execution.average_price == pytest.approx(0.525)
    assert execution.slippage == pytest.approx(0.005)


def test_monte_carlo_is_reproducible_and_reports_sampling_error() -> None:
    first = core.monte_carlo_gbm(100, 100, 31_557_600, 0.2, 0, 20_000, 20, 17)
    second = core.monte_carlo_gbm(100, 100, 31_557_600, 0.2, 0, 20_000, 20, 17)
    assert first.probability_up == second.probability_up
    assert first.seed == 17
    assert first.confidence_low < first.probability_up < first.confidence_high
    assert first.probability_up == pytest.approx(0.460172, abs=0.015)


def test_fee_and_risk_math() -> None:
    assert core.polymarket_fee_per_share(0.5, 0.07) == 0.0175
    analytics = core.analyze_trade(0.65, 0.5, 10, 0.07, 0.005, 1_000, 0.5, 100)
    assert analytics.net_ev_per_share == pytest.approx(0.1275)
    assert analytics.max_loss == pytest.approx(5.225)
    assert math.isfinite(analytics.suggested_quantity)


def test_all_in_budget_uses_depth_and_reports_unspent_cash() -> None:
    scenario = core.analyze_budget(
        100.0, 0.65, [core.Level(0.50, 10), core.Level(0.60, 20)], 0.07
    )
    assert scenario.shares == pytest.approx(30)
    assert scenario.unspent > 80
    assert not scenario.full_budget_executable
    assert scenario.profit_if_win == pytest.approx(30 - scenario.deployed)
