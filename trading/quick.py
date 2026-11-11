from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from config import us_credentials

from .account import AccountService, AccountSnapshot


@dataclass(frozen=True)
class QuickOrderResult:
    status: str
    order_id: str = ""
    message: str = ""
    filled_quantity: float = 0.0
    raw: dict = field(default_factory=dict)


@dataclass
class PendingSubmission:
    outcome: str
    action: str
    started_ms: int
    before_quantity: float
    result: QuickOrderResult
    next_poll: float = 0.0


class USOrderGateway:
    """Manual quick orders, using one persistent US client and no submission retries."""

    def __init__(self, account: AccountService, client: Any | None = None) -> None:
        self.account = account
        self.client = client
        self.owns_client = False
        self.lock = threading.Lock()
        self.pending: dict[str, PendingSubmission] = {}

    @property
    def available(self) -> bool:
        return self.account.mode == "live" and self.account.venue == "us" and (
            self.client is not None or all(us_credentials())
        )

    @property
    def reason(self) -> str:
        return "" if self.available else "Connect a live Polymarket US account first."

    def _client(self) -> Any:
        if self.client is None and getattr(self.account, "us_client", None) is not None:
            self.client = self.account.us_client
        if self.client is None:
            from polymarket_us import PolymarketUS

            key, secret = us_credentials()
            self.client = PolymarketUS(key_id=key, secret_key=secret, timeout=4, max_retries=0)
            self.owns_client = True
        return self.client

    def close(self) -> None:
        if self.client is not None and self.owns_client:
            self.client.close()

    def _state(self) -> AccountSnapshot:
        snapshot = self.account.snapshot()
        if not snapshot.trading_ready():
            self.account.refresh()
            raise ValueError("Refreshing positions and open orders; try again when the account is live.")
        return snapshot

    @staticmethod
    def _result(response: dict) -> QuickOrderResult:
        executions = response.get("executions") or []
        order = executions[-1].get("order", {}) if executions else response.get("order", {})
        order_id = str(response.get("id") or order.get("id") or "")
        fills = sum(float(row.get("lastShares") or 0) for row in executions
                    if row.get("type") in ("EXECUTION_TYPE_FILL", "EXECUTION_TYPE_PARTIAL_FILL"))
        fills = max(fills, float(order.get("cumQuantity") or 0))
        state = order.get("state", "")
        reject = next((row for row in reversed(executions)
                       if row.get("type") == "EXECUTION_TYPE_REJECTED"), None)
        if state == "ORDER_STATE_REJECTED" or reject is not None:
            text = (reject or {}).get("text") or (reject or {}).get("orderRejectReason") or "Order rejected."
            return QuickOrderResult("partial" if fills else "rejected", order_id, text, fills, response)
        if state == "ORDER_STATE_FILLED":
            return QuickOrderResult("filled", order_id, f"Filled {fills:g} contracts.", fills, response)
        if state in ("ORDER_STATE_CANCELED", "ORDER_STATE_EXPIRED"):
            return QuickOrderResult(
                "partial" if fills else "rejected", order_id,
                f"Filled {fills:g}; remaining quantity canceled." if fills else "No fill; order canceled.",
                fills, response,
            )
        if order_id:
            return QuickOrderResult("pending", order_id, "Order received; waiting for execution status.", fills, response)
        return QuickOrderResult("unknown", message="Submission status unknown; check the order before trading again.", raw=response)

    def _reconcile(self, market_slug: str, snapshot: AccountSnapshot) -> QuickOrderResult | None:
        submission = self.pending.get(market_slug)
        if submission is None:
            return None
        result = submission.result
        previous = result
        if result.status in ("pending", "unknown") and result.order_id:
            execution = snapshot.order_executions.get(result.order_id)
            if execution:
                result = self._result({"executions": [execution]})
                submission.result = result
            if result.status in ("pending", "unknown") and time.monotonic() >= submission.next_poll:
                submission.next_poll = time.monotonic() + 1.0
                try:
                    result = self._result(self._client().orders.retrieve(result.order_id))
                    submission.result = result
                except Exception as exc:
                    if getattr(exc, "status_code", 0) == 429:
                        submission.next_poll = time.monotonic() + 2.0
                    return result
        if result.status == "rejected":
            del self.pending[market_slug]
            return result
        if result != previous:
            return result
        if result.status in ("filled", "partial"):
            direction = 1 if submission.outcome == "Up" else -1
            expected = submission.before_quantity + (
                direction * result.filled_quantity * (1 if submission.action == "BUY" else -1)
            )
            actual = snapshot.positions.get(market_slug, 0.0)
            if (min(snapshot.positions_updated_ms, snapshot.orders_updated_ms) >= submission.started_ms
                    and market_slug not in snapshot.pending and abs(actual - expected) < 1e-4):
                del self.pending[market_slug]
                return None
        return result

    def reconcile(self, market_slug: str) -> QuickOrderResult | None:
        """Read execution status; never resubmit an uncertain order."""
        with self.lock:
            return self._reconcile(market_slug, self._state())

    def buy(
        self, market_slug: str, outcome: str, budget: float, *, armed: bool = False,
        current_price: float | None = None,
        slippage_ticks: int = 3,
    ) -> QuickOrderResult:
        return self._submit(market_slug, outcome, "BUY", budget, armed, current_price, slippage_ticks)

    def sell_all(
        self, market_slug: str, outcome: str, *, armed: bool = False,
        current_price: float | None = None,
        slippage_ticks: int = 3,
    ) -> QuickOrderResult:
        return self._submit(market_slug, outcome, "SELL", 0, armed, current_price, slippage_ticks)

    def _submit(
        self, market_slug: str, outcome: str, action: str, budget: float,
        armed: bool, current_price: float | None, slippage_ticks: int,
    ) -> QuickOrderResult:
        if not armed:
            raise ValueError("Arm live quick trading before submitting a real order.")
        if not self.available:
            raise ValueError(self.reason)
        if type(slippage_ticks) is not int or not 0 <= slippage_ticks <= 10:
            raise ValueError("Slippage must be between 0 and 10 ticks.")
        if outcome not in ("Up", "Down") or not market_slug.startswith("cpc-btc-updown-"):
            raise ValueError("Quick trading requires a Polymarket US BTC Up/Down market.")
        if action == "BUY" and (
            not math.isfinite(budget) or budget < 0.01 or budget != round(budget, 2)
        ):
            raise ValueError("Buy amount must be at least $0.01 and use whole cents.")
        if current_price is not None and (not math.isfinite(current_price) or not 0 < current_price < 1):
            raise ValueError("The live executable price is unavailable.")
        if not self.lock.acquire(blocking=False):
            raise ValueError("An order is already being submitted; wait for its status.")
        try:
            snapshot = self._state()
            unresolved = self._reconcile(market_slug, snapshot)
            if unresolved is not None and unresolved.status != "rejected":
                raise ValueError(unresolved.message or "Previous order is still being reconciled.")
            held = snapshot.positions.get(market_slug, 0.0)
            direction = 1 if outcome == "Up" else -1
            if market_slug in snapshot.pending:
                raise ValueError("This market has an open order; wait for it to finish before trading.")
            if action == "BUY":
                if held * direction < -1e-8:
                    raise ValueError("Sell the opposite position before buying this side.")
                if snapshot.buying_power is None or budget > snapshot.buying_power:
                    raise ValueError("Not enough available buying power for this quick buy.")
            elif held * direction <= 1e-8:
                raise ValueError(f"No {outcome} position is available to sell.")
            if current_price is None:
                raise ValueError("A fresh live executable price is required for quick trading.")

            payload: dict[str, Any] = {
                "marketSlug": market_slug,
                "manualOrderIndicator": "MANUAL_ORDER_INDICATOR_MANUAL",
                "synchronousExecution": False,
            }
            # Unlike limit-order price, this field is priced in the selected outcome.
            payload["slippageTolerance"] = {
                "currentPrice": {"value": f"{current_price:.4f}", "currency": "USD"},
                "ticks": slippage_ticks,
            }
            if action == "BUY":
                payload.update({
                    "intent": "ORDER_INTENT_BUY_LONG" if outcome == "Up" else "ORDER_INTENT_BUY_SHORT",
                    "type": "ORDER_TYPE_MARKET",
                    "cashOrderQty": {"value": f"{budget:.2f}", "currency": "USD"},
                    "tif": "TIME_IN_FORCE_IMMEDIATE_OR_CANCEL",
                })
            started_ms = round(time.time() * 1000)
            try:
                response = (self._client().orders.create(payload) if action == "BUY"
                            else self._client().orders.close_position(payload))
                result = self._result(response)
            except Exception as exc:
                status_code = getattr(exc, "status_code", 0)
                if status_code and 400 <= status_code < 500 and status_code not in (408, 409):
                    result = QuickOrderResult("rejected", message=getattr(exc, "message", "Order rejected."))
                else:
                    result = QuickOrderResult(
                        "unknown", message="Submission status unknown; do not retry. Reconcile the account first."
                    )
            if result.status != "rejected":
                self.pending[market_slug] = PendingSubmission(
                    outcome, action, started_ms, held, result, time.monotonic() + 0.5,
                )
            self.account.refresh()
            return result
        finally:
            self.lock.release()
