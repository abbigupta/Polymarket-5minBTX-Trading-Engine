import math
import threading
from types import SimpleNamespace

import pytest

from trading.history import USPerformanceService, normalize_activity, performance_report, timestamp


SLUG = "cpc-btc-updown-5m-2026-11-01-0505z"
START = timestamp("2026-11-01T05:00:00Z")
END = timestamp("2026-11-01T06:00:00Z")


def usd(value):
    return {"value": str(value), "currency": "USD"}


def trade(identifier="t1", intent="BUY_SHORT", at="2026-11-01T05:06:00Z", pnl=None):
    value = {
        "id": identifier, "marketSlug": SLUG, "state": "TRADE_STATE_NEW", "createTime": at,
        "qty": "0", "qtyDecimal": ".69", "price": usd(.29), "cost": usd(.4999), "isAggressor": True,
        "aggressorExecution": {"commissionNotionalCollected": usd(.01),
                              "order": {"intent": "ORDER_INTENT_" + intent,
                                        "commissionNotionalTotalCollected": usd(99)}},
        "passiveExecution": {"commissionNotionalCollected": usd(-99)},
    }
    if pnl is not None:
        value.update(realizedPnl=usd(pnl), costBasis=usd(.50), cost=usd(.3902), price=usd(.42))
    return {"type": "ACTIVITY_TYPE_TRADE", "trade": value}


def settlement():
    return {"type": "ACTIVITY_TYPE_POSITION_RESOLUTION", "positionResolution": {
        "marketSlug": SLUG, "updateTime": "2026-11-01T05:10:15Z", "side": "POSITION_RESOLUTION_SIDE_SHORT",
        "beforePosition": {"netPositionDecimal": "2.46", "realized": usd(-.0897),
                           "fees": usd(.04), "baseCost": usd(.9594), "cost": usd(.9994)},
        "afterPosition": {"netPositionDecimal": "0", "realized": usd(-1.0491), "cost": usd(0)},
    }}


def test_own_fill_fees_fractional_contracts_and_no_price_are_preserved():
    value = normalize_activity(trade())
    assert value["quantity"] == .69
    assert value["price"] == pytest.approx(.71)
    assert value["fees"] == .01
    assert value["side"] == "BUY" and value["outcome"] == "Down"
    assert value["pnl"] == 0


def test_settlement_releases_remaining_entry_fees_once_and_uses_held_side():
    value = normalize_activity(settlement())
    assert value["outcome"] == "Up"  # Resolution side is the winner, not the user's holdings.
    assert value["pnl"] == pytest.approx(-.9994)
    assert value["fees"] == 0  # This fee was already charged on the entry fill.
    assert value["cost_basis"] == .9994


def test_legacy_settlement_without_fee_fields_uses_actual_payout_minus_cost():
    row = settlement()
    resolution = row["positionResolution"]
    resolution["side"] = "POSITION_RESOLUTION_SIDE_LONG"
    resolution["beforePosition"].pop("fees")
    resolution["beforePosition"].pop("baseCost")
    assert normalize_activity(row)["pnl"] == pytest.approx(2.46 - .9994)


def test_reported_buy_side_realization_is_not_discarded():
    row = normalize_activity(trade("netting", "BUY_LONG", pnl=.25))
    assert row["pnl"] == .25
    report = performance_report([row], START, END)
    assert report["metrics"]["net_realized_pnl"] == .25


def test_realized_range_uses_api_cost_basis_without_needing_prior_entry():
    entry = normalize_activity(trade(at="2026-11-01T04:59:00Z"))
    exit = normalize_activity(trade("t2", "SELL_SHORT", pnl=-.11))
    report = performance_report([entry, exit], START, END)
    values = report["metrics"]
    assert values["net_realized_pnl"] == -.11
    assert values["fees"] == .01
    assert values["fills"] == 1 and values["losses"] == 1
    assert values["roi"] == pytest.approx(-.22)
    assert report["equity_curve"][-1][1] == -.11


def test_metrics_drawdown_wins_and_current_mark_are_separate():
    lose = normalize_activity(trade("loss", "SELL_SHORT", pnl=-.11))
    win = normalize_activity(trade("win", "SELL_LONG", at="2026-11-01T05:20:00Z", pnl=.5))
    win["market"] = SLUG.replace("0505z", "0520z")
    positions = [{"marketMetadata": {"slug": SLUG}, "netPositionDecimal": "-.5",
                  "cashValue": usd(.4), "cost": usd(.3)}]
    report = performance_report([lose, win], START, END, positions)
    values = report["metrics"]
    assert values["net_realized_pnl"] == pytest.approx(.39)
    assert values["unrealized_pnl"] == pytest.approx(.1)
    assert values["win_rate"] == .5
    assert values["profit_factor"] == pytest.approx(.5 / .11)
    assert values["max_drawdown"] == .11
    assert values["fills"] == 2 and values["markets"] == 2


def test_missing_pnl_and_fees_are_unavailable_instead_of_zero():
    value = normalize_activity(trade(intent="SELL_SHORT"))
    value["fees"] = None
    report = performance_report([value], START, END)
    assert report["metrics"]["net_realized_pnl"] is None
    assert report["metrics"]["fees"] is None
    assert len(report["warnings"]) == 2


def test_filter_only_btc_five_minute_and_date_interval():
    other = trade()
    other["trade"]["marketSlug"] = SLUG.replace("5m", "15m")
    assert normalize_activity(other) is None
    assert performance_report([normalize_activity(trade())], END, END + 100)["metrics"]["fills"] == 0


def test_paginated_history_is_deduplicated_cached_and_read_only(tmp_path, monkeypatch):
    calls = []
    pages = [{"activities": [trade()], "nextCursor": "older", "eof": False},
             {"activities": [trade(), settlement()], "eof": True}]

    def activities(params):
        calls.append(params)
        return pages[len(calls) - 1]

    account = SimpleNamespace(mode="live", venue="us", lock=threading.Lock(),
                              us_client=SimpleNamespace(portfolio=SimpleNamespace(activities=activities)),
                              _us_data={"positions": {"positions": {}}})
    service = USPerformanceService(account, tmp_path)
    timer = SimpleNamespace(now=100.)
    monkeypatch.setattr("trading.history.time.monotonic", lambda: timer.now)

    def wait(delay):
        timer.now += delay
        return False

    service.stop_event = SimpleNamespace(wait=wait)
    result = service.fetch(START, END)
    assert len(calls) == 2 and calls[1]["cursor"] == "older"
    assert timer.now >= 101.25
    assert result["metrics"]["fills"] == 1
    assert len(result["trades"]) == 2
    service.fetch(START + 1000, END)
    assert len(calls) == 2
    assert service.cache_path.exists()
    assert service.cache_path.stat().st_mode & 0o777 == 0o600
    assert math.isfinite(service.coverage_start)


def test_history_errors_preserve_cached_events_and_sanitize_server_html(tmp_path):
    def fail(_):
        raise SimpleRateLimit()

    class SimpleRateLimit(Exception):
        status_code = 429

    account = SimpleNamespace(mode="live", venue="us", us_client=SimpleNamespace(
        portfolio=SimpleNamespace(activities=fail)))
    service = USPerformanceService(account, tmp_path)
    service.events["previous"] = {"id": "previous"}
    with pytest.raises(RuntimeError, match="rate limited"):
        service.fetch(START, END)
    assert service.events == {"previous": {"id": "previous"}}
