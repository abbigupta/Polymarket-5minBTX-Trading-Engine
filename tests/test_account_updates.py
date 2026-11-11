from types import SimpleNamespace

import httpx
import pytest
from polymarket_us.errors import AuthenticationError, RateLimitError

from trading.account import AccountService


SLUG = "cpc-btc-updown-5m-fixture"


def balance(cash=55.1234, buying_power=44.1234):
    return {"currency": "USD", "currentBalance": cash, "buyingPower": buying_power,
            "assetNotional": 10.0, "openOrders": 11.0}


def position(quantity=2.5):
    return {"positionId": "position-1", "netPositionDecimal": str(quantity),
            "marketMetadata": {"slug": SLUG}}


def order(state="ORDER_STATE_PENDING_RISK"):
    return {"id": "order-1", "marketSlug": SLUG, "intent": "ORDER_INTENT_BUY_LONG", "state": state}


def api_error(error_type, status):
    request = httpx.Request("GET", "https://example.invalid/account/balances")
    return error_type("fixture account error", response=httpx.Response(status, request=request))


@pytest.fixture
def account(monkeypatch):
    clock = SimpleNamespace(now=1_800_000_000_000)
    monkeypatch.setenv("POLYMARKET_VENUE", "us")
    monkeypatch.setattr("trading.account.time.time", lambda: clock.now / 1000)
    service = AccountService("live", SimpleNamespace(authenticated=False))
    service._apply_us_data("balances", {"balances": [balance()]}, received_ms=clock.now)
    service._apply_us_data("positions", {"positions": {"position-1": position()}}, received_ms=clock.now)
    service._apply_us_data("orders", {"orders": [order()]}, received_ms=clock.now)
    return service, clock


def test_transient_rate_limit_keeps_last_success_and_auth_failure_blocks(account):
    service, clock = account
    before = service.snapshot()
    assert before.trading_ready(clock.now)
    service._us_read_failed(api_error(RateLimitError, 429))
    limited = service.snapshot()
    assert limited.cash_balance == before.cash_balance
    assert limited.buying_power == before.buying_power
    assert limited.positions == before.positions
    assert limited.open_orders == before.open_orders
    assert limited.updated_ms == before.updated_ms
    assert limited.positions_updated_ms == before.positions_updated_ms
    assert limited.orders_updated_ms == before.orders_updated_ms
    assert limited.trading_ready(clock.now)
    service._us_read_failed(api_error(AuthenticationError, 401))
    failed = service.snapshot()
    assert failed.cash_balance == before.cash_balance
    assert failed.positions == before.positions
    assert not failed.trading_ready(clock.now)
    clock.now += 500
    service._on_us_heartbeat()
    assert not service.snapshot().trading_ready(clock.now)


def test_current_websocket_reducers_publish_without_rest_refresh(account):
    service, clock = account
    service.refresh_event.clear()
    clock.now += 100
    service._on_us_message({"accountBalancesUpdate": {"balanceChange": {
        "beforeBalance": balance(), "afterBalance": balance(54.1, 43.1),
    }}})
    updated = service.snapshot()
    assert updated.cash_balance == 54.1
    assert updated.buying_power == 43.1
    assert updated.updated_ms == clock.now
    clock.now += 100
    service._on_us_message({"positionSubscription": {
        "beforePosition": position(), "afterPosition": position(-0.125),
    }})
    assert service.snapshot().positions == {SLUG: -0.125}
    assert service.snapshot().positions_updated_ms == clock.now
    clock.now += 100
    service._on_us_message({"orderSubscriptionUpdate": {"execution": {
        "type": "EXECUTION_TYPE_FILL", "order": order("ORDER_STATE_FILLED"),
    }}})
    assert service.snapshot().pending == {}
    assert service.snapshot().open_orders == ()
    assert service.snapshot().orders_updated_ms == clock.now
    clock.now += 100
    service._on_us_message({"positionSubscription": {
        "beforePosition": position(-0.125), "afterPosition": position(0),
    }})
    assert service.snapshot().positions == {}
    assert not service.refresh_event.is_set()


def test_websocket_snapshots_replace_component_state(account):
    service, clock = account
    clock.now += 100
    service._on_us_message({"accountBalancesSnapshot": {"balances": [balance(60, 60)]}})
    service._on_us_message({"positionSubscriptionSnapshot": {"positions": {}, "eof": True}})
    service._on_us_message({"orderSubscriptionSnapshot": {"orders": [], "eof": True}})
    snapshot = service.snapshot()
    assert snapshot.cash_balance == 60
    assert snapshot.positions == snapshot.pending == {}
    assert snapshot.open_orders == ()
    assert snapshot.trading_ready(clock.now)


def test_heartbeat_preserves_data_versions_and_disconnect_eventually_blocks(account):
    service, clock = account
    original = service.snapshot()
    clock.now += 25_000
    service._on_us_heartbeat()
    healthy = service.snapshot()
    assert healthy.stream_updated_ms == clock.now
    assert healthy.updated_ms == original.updated_ms
    assert healthy.positions_updated_ms == original.positions_updated_ms
    assert healthy.orders_updated_ms == original.orders_updated_ms
    assert healthy.trading_ready(clock.now)
    clock.now += 30_001
    disconnected = service.snapshot()
    assert not disconnected.trading_ready(clock.now)
    assert disconnected.cash_balance == original.cash_balance
    assert disconnected.positions == original.positions


def test_older_rest_result_cannot_overwrite_new_websocket_balance(account):
    service, clock = account
    started = clock.now
    clock.now += 100
    service._on_us_message({"accountBalancesUpdate": {"balanceChange": {
        "afterBalance": balance(56, 45),
    }}})
    clock.now += 100
    accepted = service._apply_us_data(
        "balances", {"balances": [balance(55, 44)]},
        received_ms=clock.now, started_ms=started,
    )
    assert not accepted
    assert service.snapshot().cash_balance == 56
    assert service.snapshot().buying_power == 45


def test_rate_limit_cooldown_cannot_be_bypassed_by_refresh_or_websocket(account, monkeypatch):
    service, _clock = account
    timer = SimpleNamespace(now=100.0)
    monkeypatch.setattr("trading.account.time.monotonic", lambda: timer.now)
    service._us_last_read = timer.now
    service._us_next_poll = 200
    service._us_read_failed(api_error(RateLimitError, 429))
    for _ in range(20):
        service.refresh()
        service._on_us_message({"heartbeat": {}})
        service._on_us_message({"accountBalancesUpdate": {}})
        assert not service._us_read_due()
    timer.now = 101.999
    assert not service._us_read_due()
    timer.now = 102
    assert service._us_read_due()
    service._us_last_read = timer.now
    service._us_read_failed(api_error(RateLimitError, 429))
    timer.now = 105.999
    service.refresh()
    assert not service._us_read_due()
    timer.now = 106
    assert service._us_read_due()
    error = api_error(RateLimitError, 429)
    error.response.headers["Retry-After"] = "10"
    service._us_read_failed(error)
    timer.now = 115.999
    assert not service._us_read_due()
    timer.now = 116
    assert service._us_read_due()


def test_refresh_respects_minimum_read_spacing(account, monkeypatch):
    service, _clock = account
    monkeypatch.setattr("trading.account.time.monotonic", lambda: 100.0)
    service._us_last_read = 100
    service._us_next_poll = 200
    service.refresh()
    assert not service._us_read_due(101.249)
    assert service._us_read_due(101.25)
    service.refresh_event.clear()
    assert not service._us_read_due(101.25)
    assert service._us_read_due(200)


def test_heartbeat_cannot_make_an_incomplete_account_ready(monkeypatch):
    monkeypatch.setenv("POLYMARKET_VENUE", "us")
    service = AccountService("live", SimpleNamespace(authenticated=False))
    service._apply_us_data("balances", {"balances": [balance()]})
    service._on_us_heartbeat()
    assert service.snapshot().cash_balance == 55.1234
    assert not service.snapshot().trading_ready()


def test_order_snapshot_waits_for_last_page_before_replacing_good_orders(account):
    service, clock = account
    previous = service.snapshot()
    clock.now += 100
    service._on_us_message({"orderSubscriptionSnapshot": {
        "orders": [dict(order(), id="first-page")], "eof": False,
    }})
    assert service.snapshot().open_orders == previous.open_orders
    assert service.snapshot().orders_updated_ms == previous.orders_updated_ms
    service._on_us_message({"orderSubscriptionSnapshot": {
        "orders": [dict(order(), id="second-page")], "eof": True,
    }})
    assert {row["id"] for row in service.snapshot().open_orders} == {"first-page", "second-page"}


def test_position_update_uses_previous_metadata_when_zeroing_position(account):
    service, clock = account
    clock.now += 100
    service.refresh_event.clear()
    service._on_us_message({"positionSubscription": {
        "beforePosition": position(),
        "afterPosition": {"positionId": "position-1", "netPositionDecimal": "0"},
    }})
    assert service.snapshot().positions == {}
    assert service.snapshot().positions_updated_ms == clock.now
    assert not service.refresh_event.is_set()


def test_unknown_position_identity_requests_a_coalesced_refresh(account, monkeypatch):
    service, _clock = account
    previous = service.snapshot()
    monkeypatch.setattr("trading.account.time.monotonic", lambda: 100.0)
    service._us_last_read = 100
    service._us_next_poll = 200
    service.refresh_event.clear()
    for _ in range(3):
        service._on_us_message({"positionSubscription": {
            "beforePosition": {"netPositionDecimal": "2.5"},
            "afterPosition": {"netPositionDecimal": "0"},
        }})
    assert service.snapshot().positions == previous.positions
    assert service.snapshot().positions_updated_ms == previous.positions_updated_ms
    assert service.refresh_event.is_set()
    assert not service._us_read_due(101.249)
    assert service._us_read_due(101.25)


def test_fill_between_order_snapshot_pages_is_not_resurrected(account):
    service, clock = account
    clock.now += 100
    service._on_us_message({"orderSubscriptionSnapshot": {
        "orders": [order()], "eof": False,
    }})
    clock.now += 100
    service._on_us_message({"orderSubscriptionUpdate": {"execution": {
        "type": "EXECUTION_TYPE_FILL", "order": order("ORDER_STATE_FILLED"),
    }}})
    assert service.snapshot().open_orders == ()
    clock.now += 100
    service._on_us_message({"orderSubscriptionSnapshot": {
        "orders": [dict(order(), id="other-order")], "eof": True,
    }})
    assert [row["id"] for row in service.snapshot().open_orders] == ["other-order"]


def test_websocket_error_queues_refresh_and_keeps_recent_account_values(account):
    service, clock = account
    service._us_stream_connected = True
    clock.now += 100
    service._on_us_heartbeat()
    previous = service.snapshot()
    assert previous.stream_updated_ms == clock.now
    service.refresh_event.clear()
    service._on_us_message({
        "requestId": "terminal-positions", "subscriptionType": "SUBSCRIPTION_TYPE_POSITION",
        "error": "Subscription rejected",
    })
    current = service.snapshot()
    assert not service._us_stream_connected
    assert current.stream_updated_ms == 0
    assert service.refresh_event.is_set()
    assert current.cash_balance == previous.cash_balance
    assert current.positions == previous.positions
    assert current.open_orders == previous.open_orders
    assert current.updated_ms == previous.updated_ms
    assert current.trading_ready(clock.now)


def test_private_execution_survives_account_refresh(account):
    service, clock = account
    execution = {'type': 'EXECUTION_TYPE_EXPIRED', 'order': order('ORDER_STATE_EXPIRED')}
    service._on_us_message({'orderSubscriptionUpdate': {'execution': execution}})
    assert service.snapshot().order_executions['order-1'] == execution
    service._apply_us_data('balances', {'balances': [balance()]}, received_ms=clock.now + 1)
    assert service.snapshot().order_executions['order-1'] == execution
    assert not service.refresh_event.is_set()
