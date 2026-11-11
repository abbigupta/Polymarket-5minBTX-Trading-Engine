from __future__ import annotations

import asyncio
import math
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from typing import Any

from config import account_venue, us_credentials

from market_data.polymarket import fetch_portfolio_value

from .history import amount, timestamp
from .live import LiveOrderGateway


@dataclass(frozen=True)
class AccountSnapshot:
    wallet: str = ""
    cash_balance: float | None = None
    portfolio_value: float | None = None
    updated_ms: int = 0
    error: str = ""
    venue: str = ""
    status: str = ""
    buying_power: float | None = None
    open_orders_value: float | None = None
    positions_count: int = 0
    positions: dict[str, float] = field(default_factory=dict)
    pending: dict[str, frozenset[str]] = field(default_factory=dict)
    open_orders: tuple[dict, ...] = ()
    positions_updated_ms: int = 0
    orders_updated_ms: int = 0
    positions_status: str = "Unknown"
    orders_status: str = "Unknown"
    stream_updated_ms: int = 0
    position_costs: dict[str, float] = field(default_factory=dict)
    position_entry_prices: dict[str, float] = field(default_factory=dict)
    entry_fills: tuple[dict, ...] = ()
    order_executions: dict[str, dict] = field(default_factory=dict)

    def trading_ready(self, now_ms: int | None = None) -> bool:
        now_ms = round(time.time() * 1000) if now_ms is None else now_ms
        last_read = min(self.updated_ms, self.positions_updated_ms, self.orders_updated_ms)
        return (
            self.status == self.positions_status == self.orders_status == "Live"
            and self.cash_balance is not None and last_read > 0
            and now_ms - max(last_read, self.stream_updated_ms) <= 30_000
        )

    @property
    def total_equity(self) -> float | None:
        if self.cash_balance is None or self.portfolio_value is None:
            return None
        return self.cash_balance + self.portfolio_value


class AccountService:
    def __init__(self, mode: str, gateway: LiveOrderGateway, demo_balance: float = 1_000.0) -> None:
        self.mode = mode
        self.venue = account_venue()
        self.gateway = gateway
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.refresh_event = threading.Event()
        self.thread: threading.Thread | None = None
        self.stream_thread: threading.Thread | None = None
        self.us_client: Any | None = None
        self._us_data: dict[str, dict | None] = dict.fromkeys(("balances", "positions", "orders"))
        self._us_versions = dict.fromkeys(self._us_data, 0)
        self._us_deltas: dict[str, dict] = {"positions": {}, "orders": {}}
        self._us_order_pages: list[dict] | None = None
        self._us_order_page_changes: dict[str, dict | None] = {}
        self._us_fills: dict[str, dict] = {}
        self._us_stream_connected = False
        self._us_stream_epoch_ms = 0
        self._us_last_read = -float("inf")
        self._us_next_poll = 0.0
        self._us_retry_at = 0.0
        self._us_backoff = 0.0
        self.value = AccountSnapshot(
            cash_balance=demo_balance if mode == "demo" else None,
            portfolio_value=0.0 if mode == "demo" else None,
            updated_ms=round(time.time() * 1000) if mode == "demo" else 0,
            error="" if mode == "demo" else "",
            venue="Paper" if mode == "demo" else "Polymarket US" if self.venue == "us" else "Polymarket",
            status="Simulated" if mode == "demo" else "Connecting",
        )

    def start(self) -> None:
        if self.mode == "demo" or self.thread:
            return
        self.thread = threading.Thread(target=self._run, name="account-balance", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        self.refresh_event.set()
        if self.thread:
            self.thread.join(timeout=6)
        if self.stream_thread:
            self.stream_thread.join(timeout=3)
        if self.us_client is not None:
            self.us_client.close()

    def refresh(self) -> None:
        self.refresh_event.set()

    def snapshot(self) -> AccountSnapshot:
        with self.lock:
            return self.value

    def _run(self) -> None:
        if self.venue == "us":
            self._run_us()
            return
        while not self.stop_event.is_set():
            wallet = os.getenv("POLYMARKET_WALLET_ADDRESS", "")
            cash = None
            positions = None
            errors: list[str] = []
            if not re.fullmatch(r"0x[0-9a-fA-F]{40}", wallet):
                errors.append("set a valid POLYMARKET_WALLET_ADDRESS")
            else:
                try:
                    positions = fetch_portfolio_value(wallet)
                except Exception as exc:
                    errors.append(f"portfolio: {exc}")
                if self.gateway.authenticated:
                    try:
                        cash = self.gateway.collateral_balance()
                    except Exception as exc:
                        errors.append(f"cash: {exc}")
                else:
                    errors.append("cash requires live SDK credentials")
            with self.lock:
                self.value = AccountSnapshot(
                    wallet, cash, positions, round(time.time() * 1000), "; ".join(errors)
                )
            self.refresh_event.wait(0.5)
            self.refresh_event.clear()

    @staticmethod
    def parse_us_balance(
        response: dict, positions: dict | None = None, orders: dict | None = None,
    ) -> AccountSnapshot:
        if positions is not None and not isinstance(positions.get("positions"), dict):
            raise ValueError("US positions response is incomplete")
        if orders is not None and not isinstance(orders.get("orders"), list):
            raise ValueError("US open orders response is incomplete")
        usd = next((row for row in response.get("balances", []) if row.get("currency") == "USD"), None)
        if usd is None:
            raise ValueError("Polymarket US returned no USD balance")

        def number(name: str) -> float | None:
            return float(usd[name]) if usd.get(name) is not None else None

        cash = number("currentBalance")
        quantities: dict[str, float] = {}
        costs: dict[str, float] = {}
        entry_prices: dict[str, float] = {}
        for key, row in (positions or {}).get("positions", {}).items():
            slug = (row.get("marketMetadata") or {}).get("slug") or key
            quantity = float(row.get("netPositionDecimal", row.get("netPosition", 0)))
            if not row.get("expired") and abs(quantity) > 1e-8:
                quantities[slug] = quantities.get(slug, 0.0) + quantity
                cost = row.get("cost")
                cost = cost.get("value") if isinstance(cost, dict) else cost
                try:
                    cost = float(cost)
                    if math.isfinite(cost) and cost >= 0:
                        costs[slug] = costs.get(slug, 0.0) + cost
                except (TypeError, ValueError):
                    pass
                entry = row.get("avgPx")
                entry = entry.get("value") if isinstance(entry, dict) else entry
                try:
                    entry = float(entry)
                    if math.isfinite(entry) and 0 <= entry <= 1:
                        entry_prices[slug] = entry
                except (TypeError, ValueError):
                    pass
        pending: dict[str, set[str]] = {}
        open_orders: list[dict] = []
        terminal = {"ORDER_STATE_FILLED", "ORDER_STATE_CANCELED", "ORDER_STATE_REJECTED",
                    "ORDER_STATE_EXPIRED", "ORDER_STATE_REPLACED"}
        for row in (orders or {}).get("orders", []):
            if row.get("state") in terminal:
                continue
            slug = row.get("marketSlug") or (row.get("marketMetadata") or {}).get("slug")
            if not slug:
                continue
            intent = row.get("intent", "")
            side = "Up" if intent.endswith("LONG") else "Down" if intent.endswith("SHORT") else "Unknown"
            pending.setdefault(slug, set()).add(side)
            open_orders.append(row)
        now_ms = round(time.time() * 1000)
        return AccountSnapshot(
            cash_balance=cash if cash is not None else number("displayedCash"),
            portfolio_value=number("assetNotional"),
            updated_ms=now_ms, venue="Polymarket US", status="Live",
            buying_power=number("buyingPower"), open_orders_value=number("openOrders"),
            positions_count=len(quantities), positions=quantities,
            pending={slug: frozenset(sides) for slug, sides in pending.items()},
            open_orders=tuple(open_orders),
            positions_updated_ms=now_ms if positions is not None else 0,
            orders_updated_ms=now_ms if orders is not None else 0,
            positions_status="Live" if positions is not None else "Unknown",
            orders_status="Live" if orders is not None else "Unknown",
            position_costs=costs,
            position_entry_prices=entry_prices,
        )

    def _us_positions(self) -> dict:
        positions: dict = {}
        cursor = ""
        while True:
            params: dict[str, Any] = {"limit": 100}
            if cursor:
                params["cursor"] = cursor
            response = self.us_client.portfolio.positions(params)
            if not isinstance(response.get("positions"), dict):
                raise ValueError("US positions response is incomplete")
            positions.update(response["positions"])
            next_cursor = response.get("nextCursor", "")
            if not next_cursor or response.get("eof") or next_cursor == cursor:
                break
            cursor = next_cursor
        return {"positions": positions}

    def _apply_us_data(
        self, part: str, payload: dict, received_ms: int | None = None,
        started_ms: int | None = None,
    ) -> bool:
        received_ms = round(time.time() * 1000) if received_ms is None else received_ms
        with self.lock:
            if started_ms is not None and started_ms < self._us_versions[part]:
                return False
            if part == "positions":
                rows = payload.get("positions")
                if not isinstance(rows, dict):
                    raise ValueError("US positions response is incomplete")
                payload = {"positions": {
                    (row.get("marketMetadata") or {}).get("slug") or key: row
                    for key, row in rows.items()
                }}
            elif part == "orders" and not isinstance(payload.get("orders"), list):
                raise ValueError("US open orders response is incomplete")
            elif part == "balances" and not isinstance(payload.get("balances"), list):
                raise ValueError("US balances response is incomplete")
            if part in self._us_deltas and self._us_deltas[part]:
                rows = (dict(payload["positions"]) if part == "positions" else
                        {row["id"]: row for row in payload["orders"]})
                for key, (timestamp, row) in self._us_deltas[part].items():
                    if started_ms is None or timestamp >= started_ms:
                        if row is None:
                            rows.pop(key, None)
                        else:
                            rows[key] = row
                payload = {part: rows if part == "positions" else list(rows.values())}
                self._us_deltas[part].clear()
            candidate = dict(self._us_data, **{part: payload})
            snapshot = None
            if candidate["balances"] is not None:
                snapshot = self.parse_us_balance(
                    candidate["balances"], candidate["positions"], candidate["orders"],
                )
            self._us_data[part] = payload
            self._us_versions[part] = received_ms
            if snapshot is not None:
                self.value = replace(
                    snapshot, updated_ms=self._us_versions["balances"],
                    positions_updated_ms=self._us_versions["positions"],
                    orders_updated_ms=self._us_versions["orders"],
                    stream_updated_ms=self.value.stream_updated_ms,
                    entry_fills=tuple(self._us_fills.values()),
                    order_executions=self.value.order_executions,
                )
            return True

    def _collect_us_fill(self, execution: dict) -> None:
        if execution.get("type") not in ("EXECUTION_TYPE_FILL", "EXECUTION_TYPE_PARTIAL_FILL"):
            return
        order = execution.get("order") or {}
        intent = {
            "ORDER_INTENT_BUY_LONG": ("BUY", "Up"), "ORDER_INTENT_SELL_LONG": ("SELL", "Up"),
            "ORDER_INTENT_BUY_SHORT": ("BUY", "Down"), "ORDER_INTENT_SELL_SHORT": ("SELL", "Down"),
        }.get(order.get("intent"))
        quantity = amount(execution.get("lastShares", execution.get("qtyDecimal")))
        price = amount(execution.get("lastPx"))
        event_ms = timestamp(execution.get("transactTime"))
        slug = order.get("marketSlug") or (order.get("marketMetadata") or {}).get("slug")
        trade_id = execution.get("tradeId")
        if (intent is None or not slug or not trade_id or not event_ms or quantity is None
                or quantity <= 0 or price is None or not 0 <= price <= 1):
            return
        side, outcome = intent
        fill = {"id": f"trade:{trade_id}", "timestamp_ms": event_ms, "market": slug,
                "kind": "Trade", "outcome": outcome, "side": side, "quantity": quantity,
                "price": round(1 - price, 10) if outcome == "Down" else price}
        with self.lock:
            self._us_fills[fill["id"]] = fill
            if len(self._us_fills) > 2000:
                del self._us_fills[next(iter(self._us_fills))]
            self.value = replace(self.value, entry_fills=tuple(self._us_fills.values()))

    def _apply_us_delta(self, part: str, key: str, row: dict | None) -> None:
        with self.lock:
            current = self._us_data[part]
            if current is None:
                self._us_deltas[part][key] = (round(time.time() * 1000), row)
                return
            rows = (dict(current["positions"]) if part == "positions" else
                    {item["id"]: item for item in current["orders"]})
            if row is None:
                rows.pop(key, None)
            else:
                rows[key] = row
            payload = {part: rows if part == "positions" else list(rows.values())}
            self._apply_us_data(part, payload)

    def _on_us_heartbeat(self) -> None:
        with self.lock:
            if min(self._us_versions.values()) >= self._us_stream_epoch_ms:
                self.value = replace(self.value, stream_updated_ms=round(time.time() * 1000))

    def _on_us_message(self, message: dict) -> None:
        try:
            if message.get("error"):
                self._us_stream_connected = False
                with self.lock:
                    self.value = replace(self.value, stream_updated_ms=0)
                self.refresh()
                return
            if "heartbeat" in message:
                self._on_us_heartbeat()
                return
            if "accountBalancesSnapshot" in message:
                self._apply_us_data("balances", message["accountBalancesSnapshot"])
            elif "accountBalancesUpdate" in message:
                balance = message["accountBalancesUpdate"]["balanceChange"]["afterBalance"]
                if balance and balance.get("currency") == "USD":
                    self._apply_us_data("balances", {"balances": [balance]})
            elif "positionSubscriptionSnapshot" in message:
                self._apply_us_data("positions", message["positionSubscriptionSnapshot"])
            elif "positionSubscription" in message:
                update = message["positionSubscription"]
                row = update.get("afterPosition")
                before = update.get("beforePosition") or {}
                slug = (((row or {}).get("marketMetadata") or {}).get("slug")
                        or (before.get("marketMetadata") or {}).get("slug"))
                if slug:
                    self._apply_us_delta("positions", slug, row)
                else:
                    self.refresh()
            elif "orderSubscriptionSnapshot" in message:
                page = message["orderSubscriptionSnapshot"]
                self._us_order_pages = (self._us_order_pages or []) + page["orders"]
                if page.get("eof", True):
                    rows = {row["id"]: row for row in self._us_order_pages}
                    for key, row in self._us_order_page_changes.items():
                        if row is None:
                            rows.pop(key, None)
                        else:
                            rows[key] = row
                    self._apply_us_data("orders", {"orders": list(rows.values())})
                    self._us_order_pages = None
                    self._us_order_page_changes.clear()
            elif "orderSubscriptionUpdate" in message:
                execution = message["orderSubscriptionUpdate"]["execution"]
                self._collect_us_fill(execution)
                row = execution["order"]
                with self.lock:
                    executions = dict(self.value.order_executions)
                    executions[row["id"]] = execution
                    if len(executions) > 500:
                        del executions[next(iter(executions))]
                    self.value = replace(self.value, order_executions=executions)
                terminal = row.get("state") in {
                    "ORDER_STATE_FILLED", "ORDER_STATE_CANCELED", "ORDER_STATE_REJECTED",
                    "ORDER_STATE_EXPIRED", "ORDER_STATE_REPLACED",
                }
                row_id = row["id"]
                row = None if terminal else row
                if self._us_order_pages is not None:
                    self._us_order_page_changes[row_id] = row
                self._apply_us_delta("orders", row_id, row)
        except (KeyError, TypeError, ValueError):
            self.refresh()

    def _us_read_due(self, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        return (now >= max(self._us_last_read + 1.25, self._us_retry_at)
                and (self.refresh_event.is_set() or now >= self._us_next_poll))

    def _us_read_failed(self, exc: Exception) -> None:
        code = getattr(exc, "status_code", None)
        self._us_backoff = min(30.0, max(2.0, self._us_backoff * 2))
        headers = getattr(getattr(exc, "response", None), "headers", {})
        try:
            delay = max(self._us_backoff, float(headers.get("retry-after", 0)))
        except (ValueError, TypeError):
            delay = self._us_backoff
        self._us_retry_at = time.monotonic() + delay
        auth_error = code in (401, 403)
        message = (
            "US authentication failed. Check the US Key ID, Secret Key, and API permissions."
            if auth_error else "Account refresh rate limited · keeping last confirmed values."
            if code == 429 else "Account refresh delayed · keeping last live values."
        )
        with self.lock:
            self.value = replace(
                self.value, error=message,
                status="Authentication failed" if auth_error else self.value.status,
            )

    def _run_us(self) -> None:
        from polymarket_us import PolymarketUS

        key, secret = us_credentials()
        if not key or not secret:
            with self.lock:
                self.value = AccountSnapshot(
                    venue="Polymarket US", status="Not connected",
                    error="Set POLYMARKET_API_KEY and POLYMARKET_API_SECRET in .env",
                )
            return
        self.us_client = PolymarketUS(key_id=key, secret_key=secret, timeout=4, max_retries=0)
        self.stream_thread = threading.Thread(
            target=lambda: asyncio.run(self._us_stream()), name="us-account-stream", daemon=True,
        )
        self.stream_thread.start()
        with ThreadPoolExecutor(max_workers=3, thread_name_prefix="us-account-read") as executor:
            while not self.stop_event.is_set():
                if not self._us_read_due():
                    self.stop_event.wait(0.1)
                    continue
                self.refresh_event.clear()
                self._us_last_read = time.monotonic()
                started_ms = round(time.time() * 1000)
                reads = {
                    "balances": executor.submit(self.us_client.account.balances),
                    "positions": executor.submit(self._us_positions),
                    "orders": executor.submit(self.us_client.orders.list),
                }
                errors = []
                for part, future in reads.items():
                    try:
                        self._apply_us_data(part, future.result(), started_ms=started_ms)
                    except Exception as exc:
                        errors.append(exc)
                if errors:
                    errors.sort(key=lambda exc: getattr(exc, "status_code", 0) not in (401, 403))
                    self._us_read_failed(errors[0])
                else:
                    self._us_backoff = 0.0
                self._us_next_poll = (self._us_retry_at if errors else
                                      time.monotonic() + (15 if self._us_stream_connected else 5))

    async def _us_stream(self) -> None:
        while not self.stop_event.is_set():
            stream = self.us_client.ws.private()
            stream.on("message", self._on_us_message)
            try:
                await asyncio.wait_for(stream.connect(), timeout=4)
                self._us_stream_connected = True
                with self.lock:
                    self._us_stream_epoch_ms = round(time.time() * 1000)
                    self.value = replace(self.value, stream_updated_ms=0)
                await stream.subscribe_account_balance("terminal-balance")
                await stream.subscribe_positions("terminal-positions")
                await stream.subscribe_orders("terminal-orders")
                await stream.subscribe_all("terminal-open-orders", "SUBSCRIPTION_TYPE_ORDER_SNAPSHOT")
                self.refresh()
                while not self.stop_event.is_set() and stream.is_connected and self._us_stream_connected:
                    await asyncio.sleep(0.2)
            except Exception:
                pass
            finally:
                self._us_stream_connected = False
                self._us_order_pages = None
                self._us_order_page_changes.clear()
                try:
                    await asyncio.wait_for(stream.close(), timeout=2)
                except Exception:
                    pass
            if not self.stop_event.is_set():
                await asyncio.sleep(1)
