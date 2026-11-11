import time
from dataclasses import replace
from types import SimpleNamespace

import pytest

from trading.account import AccountService
from trading.quick import USOrderGateway


SLUG = "cpc-btc-updown-5m-2026-11-01-0350z"


def account_state(quantity=0, orders=None):
    positions = {} if not quantity else {SLUG: {
        "netPosition": str(round(quantity)), "netPositionDecimal": str(quantity),
        "marketMetadata": {"slug": SLUG},
    }}
    return AccountService.parse_us_balance(
        {"balances": [{"currency": "USD", "currentBalance": 20, "buyingPower": 20,
                       "assetNotional": 0, "openOrders": 0}]},
        {"positions": positions}, {"orders": orders or []},
    )


class FakeAccount:
    mode = "live"
    venue = "us"

    def __init__(self, state):
        self.state = state
        self.refreshes = 0

    def snapshot(self):
        return self.state

    def refresh(self):
        self.refreshes += 1


class FakeOrders:
    def __init__(self):
        self.created = []
        self.closed = []
        self.failure = None
        self.response = {"id": "order-1", "executions": [{
            "type": "EXECUTION_TYPE_FILL", "lastShares": "2.5",
            "order": {"id": "order-1", "state": "ORDER_STATE_FILLED", "cumQuantity": 2.5},
        }]}

    def create(self, payload):
        self.created.append(payload)
        if self.failure:
            raise self.failure
        return self.response

    def close_position(self, payload):
        self.closed.append(payload)
        return self.response

    def retrieve(self, _):
        return {"order": self.response["executions"][-1]["order"]}


def gateway(quantity=0, orders=None):
    account = FakeAccount(account_state(quantity, orders))
    client_orders = FakeOrders()
    return USOrderGateway(account, SimpleNamespace(orders=client_orders)), account, client_orders


def test_account_keeps_decimal_position_and_pending_side():
    state = account_state(-.125, [{"id": "pending", "marketSlug": SLUG,
                                  "intent": "ORDER_INTENT_BUY_SHORT",
                                  "state": "ORDER_STATE_PENDING_RISK"}])
    assert state.positions == {SLUG: -.125}
    assert state.pending[SLUG] == frozenset({"Down"})
    assert state.positions_status == state.orders_status == "Live"


def test_quick_buy_sends_cash_ioc_with_manual_intent_and_no_quantity():
    live, account, orders = gateway()
    result = live.buy(SLUG, "Down", 2, armed=True, current_price=.40)
    payload = orders.created[0]
    assert payload["intent"] == "ORDER_INTENT_BUY_SHORT"
    assert payload["cashOrderQty"] == {"value": "2.00", "currency": "USD"}
    assert payload["tif"] == "TIME_IN_FORCE_IMMEDIATE_OR_CANCEL"
    assert payload["slippageTolerance"]["currentPrice"]["value"] == "0.4000"
    assert payload["synchronousExecution"] is False
    assert "maxBlockTime" not in payload
    assert "quantity" not in payload
    assert result.status == "filled" and result.filled_quantity == 2.5
    assert account.refreshes == 1


def test_opposite_side_and_pending_orders_cannot_create_a_trade():
    live, account, orders = gateway(quantity=3)
    with pytest.raises(ValueError, match="opposite"):
        live.buy(SLUG, "Down", 1, armed=True)
    account.state = account_state(0, [{"marketSlug": SLUG, "intent": "ORDER_INTENT_BUY_LONG",
                                      "state": "ORDER_STATE_NEW"}])
    with pytest.raises(ValueError, match="open order"):
        live.buy(SLUG, "Down", 1, armed=True)
    assert not orders.created


def test_stale_or_unknown_positions_block_order():
    live, account, orders = gateway()
    account.state = replace(account.state, positions_updated_ms=round(time.time() * 1000) - 31_000)
    with pytest.raises(ValueError, match="Refreshing"):
        live.buy(SLUG, "Up", 1, armed=True)
    assert not orders.created


def test_recent_cached_account_remains_usable_during_rate_limit():
    live, account, orders = gateway()
    recent = round(time.time() * 1000) - 5_000
    account.state = replace(
        account.state, updated_ms=recent, positions_updated_ms=recent,
        orders_updated_ms=recent, error="429 Too Many Requests",
    )
    result = live.buy(SLUG, "Up", 1, armed=True, current_price=.5)
    assert result.status == "filled"
    assert len(orders.created) == 1


def test_sell_all_checks_actual_side_and_uses_close_position_endpoint():
    live, _, orders = gateway(quantity=-2.5)
    with pytest.raises(ValueError, match="No Up"):
        live.sell_all(SLUG, "Up", armed=True)
    result = live.sell_all(SLUG, "Down", armed=True, current_price=.39)
    assert result.status == "filled"
    assert orders.closed[0]["marketSlug"] == SLUG
    assert "quantity" not in orders.closed[0] and "intent" not in orders.closed[0]
    assert not orders.created


def test_timeout_is_unknown_and_cannot_be_retried():
    live, account, orders = gateway()
    orders.failure = TimeoutError()
    result = live.buy(SLUG, "Up", 1, armed=True, current_price=.5)
    assert result.status == "unknown"
    account.state = account_state()
    with pytest.raises(ValueError, match="unknown"):
        live.buy(SLUG, "Up", 1, armed=True, current_price=.5)
    assert len(orders.created) == 1


def test_fill_stays_locked_until_position_state_reflects_fill():
    live, account, orders = gateway()
    live.buy(SLUG, "Up", 1, armed=True, current_price=.5)
    with pytest.raises(ValueError):
        live.buy(SLUG, "Up", 1, armed=True)
    account.state = account_state(2.5)
    account.state = replace(account.state,
                            positions_updated_ms=live.pending[SLUG].started_ms + 1,
                            orders_updated_ms=live.pending[SLUG].started_ms + 1)
    assert live.reconcile(SLUG) is None
    assert len(orders.created) == 1


def test_live_arming_is_required_even_with_connected_client():
    live, _, orders = gateway()
    with pytest.raises(ValueError, match="Arm"):
        live.buy(SLUG, "Up", 1)
    assert not orders.created


def test_exchange_rejection_and_partial_fill_are_distinct():
    rejected = USOrderGateway._result({"id": "r", "executions": [{
        "type": "EXECUTION_TYPE_REJECTED", "text": "Insufficient funds",
        "order": {"state": "ORDER_STATE_REJECTED"},
    }]})
    partial = USOrderGateway._result({"id": "p", "executions": [{
        "type": "EXECUTION_TYPE_PARTIAL_FILL", "lastShares": ".25",
        "order": {"state": "ORDER_STATE_CANCELED", "cumQuantity": .25},
    }]})
    assert rejected.status == "rejected" and "funds" in rejected.message
    assert partial.status == "partial" and partial.filled_quantity == .25


def test_gateway_reuses_warm_account_client_without_closing_it():
    live, account, orders = gateway()
    closed = []
    client = SimpleNamespace(orders=orders, close=lambda: closed.append(True))
    account.us_client = client
    live.client = None
    assert live._client() is client
    live.close()
    assert not closed


def test_quick_order_requires_price_for_slippage_limit():
    live, _, orders = gateway()
    with pytest.raises(ValueError, match="executable price"):
        live.buy(SLUG, "Up", 1, armed=True)
    assert not orders.created


def test_incomplete_positions_are_unknown_not_zero():
    with pytest.raises(ValueError, match="incomplete"):
        AccountService.parse_us_balance({"balances": []}, {}, {"orders": []})


@pytest.mark.parametrize("budget, expected", [(.01, "0.01"), (.67, "0.67"), (3.25, "3.25")])
def test_custom_buy_sends_exact_dollar_amount(budget, expected):
    live, _, orders = gateway()
    result = live.buy(SLUG, "Up", budget, armed=True, current_price=.5)
    assert result.status == "filled"
    assert orders.created[0]["cashOrderQty"] == {"value": expected, "currency": "USD"}


@pytest.mark.parametrize("budget", [0, -.01, float("nan"), float("inf"), -float("inf"),
                                    .001, .009, 1.001, 1.005, 3.251])
def test_invalid_custom_buy_amount_never_submits(budget):
    live, _, orders = gateway()
    with pytest.raises(ValueError, match="Buy amount"):
        live.buy(SLUG, "Up", budget, armed=True, current_price=.5)
    assert not orders.created


def test_custom_buy_cannot_exceed_available_buying_power():
    live, _, orders = gateway()
    with pytest.raises(ValueError, match="buying power"):
        live.buy(SLUG, "Up", 20.01, armed=True, current_price=.5)
    assert not orders.created


@pytest.mark.parametrize('outcome, price', [('Up', .20), ('Down', .20), ('Down', .99)])
@pytest.mark.parametrize('action', ['BUY', 'SELL'])
def test_slippage_reference_is_selected_outcome_price_for_both_actions(outcome, price, action):
    quantity = (2.5 if outcome == 'Up' else -2.5) if action == 'SELL' else 0
    live, _, orders = gateway(quantity=quantity)
    if action == 'BUY':
        live.buy(SLUG, outcome, 1, armed=True, current_price=price, slippage_ticks=7)
        payload = orders.created[0]
    else:
        live.sell_all(SLUG, outcome, armed=True, current_price=price, slippage_ticks=7)
        payload = orders.closed[0]
    assert payload['slippageTolerance'] == {
        'currentPrice': {'value': f'{price:.4f}', 'currency': 'USD'}, 'ticks': 7,
    }


def test_private_execution_finishes_pending_order_without_rest_poll():
    live, account, orders = gateway()
    orders.response = {'id': 'order-1'}
    assert live.buy(SLUG, 'Up', 1, armed=True, current_price=.5).status == 'pending'
    def no_rest(_):
        pytest.fail('live execution must avoid a REST request')
    orders.retrieve = no_rest
    stamp = live.pending[SLUG].started_ms
    execution = {'type': 'EXECUTION_TYPE_FILL', 'lastShares': '2',
                 'order': {'id': 'order-1', 'state': 'ORDER_STATE_FILLED', 'cumQuantity': 2}}
    account.state = replace(account_state(2), positions_updated_ms=stamp, orders_updated_ms=stamp,
                            order_executions={'order-1': execution})
    assert live.reconcile(SLUG).status == 'filled'
    assert live.reconcile(SLUG) is None
    assert len(orders.created) == 1


def test_private_zero_fill_expiry_reports_failure_and_unlocks():
    live, account, orders = gateway()
    orders.response = {'id': 'order-1'}
    live.buy(SLUG, 'Down', 1, armed=True, current_price=.99)
    account.state = replace(account.state, order_executions={'order-1': {
        'type': 'EXECUTION_TYPE_EXPIRED',
        'order': {'id': 'order-1', 'state': 'ORDER_STATE_EXPIRED', 'cumQuantity': 0},
    }})
    result = live.reconcile(SLUG)
    assert result.status == 'rejected' and 'No fill' in result.message
    assert SLUG not in live.pending
    assert len(orders.created) == 1  # Never chase liquidity with another automatic order.


def test_pending_status_fallback_is_paced(monkeypatch):
    live, _, orders = gateway()
    orders.response = {'id': 'order-1'}
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr('trading.quick.time.monotonic', lambda: clock.now)
    reads = []
    orders.retrieve = lambda order_id: reads.append(order_id) or {'order': {
        'id': order_id, 'state': 'ORDER_STATE_NEW', 'cumQuantity': 0,
    }}
    live.buy(SLUG, 'Up', 1, armed=True, current_price=.5)
    live.reconcile(SLUG)
    assert reads == []
    clock.now += .5
    for _ in range(10):
        live.reconcile(SLUG)
    assert reads == ['order-1']
    clock.now += 1
    live.reconcile(SLUG)
    assert reads == ['order-1', 'order-1']


@pytest.mark.parametrize('ticks', [-1, 11, 1.5, True])
def test_invalid_slippage_never_submits(ticks):
    live, _, orders = gateway()
    with pytest.raises(ValueError, match='Slippage'):
        live.buy(SLUG, 'Up', 1, armed=True, current_price=.5, slippage_ticks=ticks)
    assert not orders.created
