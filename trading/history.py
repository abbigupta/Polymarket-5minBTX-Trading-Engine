from __future__ import annotations

import hashlib
import json
import math
import threading
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from config import us_credentials


def amount(value) -> float | None:
    if isinstance(value, dict):
        value = value.get("value")
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


def timestamp(value) -> int:
    try:
        return round(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() * 1000)
    except (TypeError, ValueError, AttributeError):
        return 0


def normalize_activity(activity: dict) -> dict | None:
    trade = activity.get("trade")
    resolution = activity.get("positionResolution")
    row = trade or resolution
    if not row:
        return None
    slug = row.get("marketSlug") or (row.get("market") or {}).get("slug", "")
    if not slug.startswith("cpc-btc-updown-5m-"):
        return None
    event_ms = timestamp(row.get("createTime") if trade else row.get("updateTime"))
    if not event_ms:
        return None
    result = {"timestamp_ms": event_ms, "market": slug, "fees": None,
              "pnl": None, "cost_basis": None, "quantity": 0.0, "price": None}
    if trade:
        if trade.get("state", "TRADE_STATE_NEW") in ("TRADE_STATE_CANCELED", "TRADE_STATE_REVERSED"):
            return None
        execution = (trade.get("aggressorExecution") if trade.get("isAggressor")
                     else trade.get("passiveExecution")) or {}
        order = execution.get("order") or {}
        intent = order.get("intent", "")
        outcome = ("Down" if intent.endswith("SHORT") else "Up" if intent.endswith("LONG")
                   else "Down" if order.get("outcomeSide") == "OUTCOME_SIDE_NO"
                   else "Up" if order.get("outcomeSide") == "OUTCOME_SIDE_YES" else "—")
        action = ("SELL" if "SELL_" in intent else "BUY" if "BUY_" in intent else
                  "SELL" if order.get("action") == "ORDER_ACTION_SELL" else
                  "BUY" if order.get("action") == "ORDER_ACTION_BUY" else "FILL")
        yes_price = amount(trade.get("price") or execution.get("lastPx"))
        price = 1 - yes_price if yes_price is not None and outcome == "Down" else yes_price
        fee = amount(execution.get("commissionNotionalCollected"))
        pnl = amount(trade.get("realizedPnl"))
        basis = amount(trade.get("costBasis"))
        cash = amount(trade.get("cost"))
        if pnl is None and action == "SELL" and basis is not None and cash is not None:
            pnl = cash - basis
        if action == "BUY" and pnl is None and basis is None:
            pnl = 0.0  # Entry fees remain in position cost until the position is closed.
        result.update(
            id="trade:" + str(trade.get("id") or execution.get("tradeId") or f"{slug}:{event_ms}"),
            kind="Trade", side=action, outcome=outcome, price=price,
            quantity=abs(amount(trade.get("qtyDecimal", execution.get("lastShares", trade.get("qty")))) or 0),
            fees=fee, pnl=pnl, cost_basis=basis,
        )
    else:
        before, after = row.get("beforePosition") or {}, row.get("afterPosition") or {}
        before_qty = amount(before.get("netPositionDecimal", before.get("netPosition"))) or 0
        after_qty = amount(after.get("netPositionDecimal", after.get("netPosition"))) or 0
        quantity = abs(before_qty - after_qty)
        if quantity < 1e-8:
            return None
        first, last = amount(before.get("realized")), amount(after.get("realized"))
        before_cost, after_cost = amount(before.get("cost")), amount(after.get("cost"))
        before_fee, after_fee = amount(before.get("fees")), amount(after.get("fees"))
        if before_fee is None and before_cost is not None and amount(before.get("baseCost")) is not None:
            before_fee = before_cost - amount(before["baseCost"])
        released_fees = before_fee - (after_fee or 0) if before_fee is not None else None
        basis = before_cost - (after_cost or 0) if before_cost is not None else None
        winner = {"POSITION_RESOLUTION_SIDE_LONG": "Up", "POSITION_RESOLUTION_SIDE_SHORT": "Down"}.get(row.get("side"))
        held = "Up" if before_qty > 0 else "Down"
        payout_price = float(winner == held) if winner is not None else None
        # Settlement pays $1 to the winning side; remaining cost already includes entry fees.
        pnl = quantity * payout_price - basis if payout_price is not None and basis is not None else (
            last - first - released_fees if None not in (first, last, released_fees) else None
        )
        result.update(
            id=f"settlement:{slug}:{event_ms}:{before_qty}", kind="Settlement", side="SETTLE",
            outcome=held, quantity=quantity, price=payout_price,
            fees=0.0, pnl=pnl, cost_basis=basis,
        )
    return result


def performance_report(events: list[dict], start_ms: int, end_ms: int, positions=()) -> dict:
    rows = sorted((row for row in events if start_ms <= row["timestamp_ms"] <= end_ms),
                  key=lambda row: (row["timestamp_ms"], row["id"]))
    fills = [row for row in rows if row["kind"] == "Trade"]
    closing = [row for row in rows if row["side"] != "BUY" or row["cost_basis"] is not None or row["pnl"] not in (None, 0)]
    known_pnl = all(row["pnl"] is not None for row in closing)
    known_fees = all(row["fees"] is not None for row in fills)
    by_market = defaultdict(float)
    equity = [(start_ms, 0.0)]
    total, peak, drawdown = 0.0, 0.0, 0.0
    for row in closing:
        if row["pnl"] is None:
            continue
        by_market[row["market"]] += row["pnl"]
        total += row["pnl"]
        peak = max(peak, total)
        drawdown = max(drawdown, peak - total)
        equity.append((row["timestamp_ms"], total))
    equity.append((end_ms, total))
    profits = [pnl for pnl in by_market.values() if pnl > 1e-8]
    losses = [pnl for pnl in by_market.values() if pnl < -1e-8]
    basis = sum(row["cost_basis"] or 0 for row in closing)
    open_pnl = []
    for row in positions:
        slug = (row.get("marketMetadata") or {}).get("slug", "")
        if not slug.startswith("cpc-btc-updown-5m-") or row.get("expired"):
            continue
        quantity = amount(row.get("netPositionDecimal", row.get("netPosition"))) or 0
        if abs(quantity) < 1e-8:
            continue
        mark, cost = amount(row.get("cashValue")), amount(row.get("cost"))
        open_pnl.append(mark - cost if mark is not None and cost is not None else None)
    warnings = []
    if not known_pnl:
        warnings.append("Some fills lack realized P/L; totals are unavailable until Polymarket supplies it.")
    if not known_fees:
        warnings.append("Some fills lack execution fees; fees are unavailable rather than assumed zero.")
    factor = (sum(profits) / -sum(losses) if losses else math.inf if profits else None)
    metrics = {
        "net_realized_pnl": total if known_pnl else None,
        "unrealized_pnl": sum(open_pnl) if all(value is not None for value in open_pnl) else None,
        "fees": sum(row["fees"] for row in fills) if known_fees else None,
        "volume": sum(row["quantity"] * row["price"] for row in fills) if all(row["price"] is not None for row in fills) else None,
        "fills": len(fills), "settlements": sum(row["kind"] == "Settlement" for row in rows),
        "markets": len(by_market), "wins": len(profits), "losses": len(losses),
        "win_rate": len(profits) / len(by_market) if by_market and known_pnl else None,
        "profit_factor": factor if known_pnl else None, "max_drawdown": drawdown if known_pnl else None,
        "average_pnl": total / len(by_market) if by_market and known_pnl else None,
        "roi": total / basis if basis > 0 and known_pnl and all(row["cost_basis"] is not None for row in closing) else None,
        "best_market": max(by_market.values()) if by_market and known_pnl else None,
        "worst_market": min(by_market.values()) if by_market and known_pnl else None,
    }
    return {"start_ms": start_ms, "end_ms": end_ms, "updated_ms": round(time.time() * 1000),
            "source": "Polymarket US · BTC 5-minute · actual fills and settlements",
            "metrics": metrics, "trades": rows, "equity_curve": equity, "warnings": warnings}


class USPerformanceService:
    def __init__(self, account, cache_dir: str | Path = "data") -> None:
        self.account = account
        key, _secret = us_credentials()
        self.cache_path = Path(cache_dir) / f"us-history-{hashlib.sha256(key.encode()).hexdigest()[:12]}.json"
        self.events: dict[str, dict] = {}
        self.lock = threading.RLock()
        self.revision = 0
        self.coverage_start = math.inf
        self.last_read = 0.0
        self.next_request = 0.0
        self.stop_event = threading.Event()
        try:
            saved = json.loads(self.cache_path.read_text())
            if saved.get("version") != 1:
                raise ValueError("History cache format changed")
            self.events = {row["id"]: row for row in saved["events"]}
            self.revision = 1
            self.coverage_start = saved["coverage_start"]
        except (OSError, ValueError, KeyError, TypeError):
            pass

    def events_snapshot(self) -> tuple[dict, ...]:
        with self.lock:
            return tuple(self.events.values())

    def fetch(self, start_ms: int, end_ms: int, progress=None, force: bool = False, cancelled=None) -> dict:
        if start_ms >= end_ms:
            raise ValueError("Choose an end time after the start time.")
        if self.account.mode != "live" or self.account.venue != "us":
            raise ValueError("Live Polymarket US credentials are required for account history.")
        if force or start_ms < self.coverage_start or time.monotonic() - self.last_read > 30:
            client = self.account.us_client
            owned = client is None
            if owned:
                from polymarket_us import PolymarketUS
                key, secret = us_credentials()
                if not key or not secret:
                    raise ValueError("Set the Polymarket US API key and secret to load account history.")
                client = PolymarketUS(key_id=key, secret_key=secret, timeout=6, max_retries=0)
            cursor = ""
            try:
                for page in range(1, 1001):
                    if cancelled and cancelled():
                        raise RuntimeError("History range changed.")
                    delay = max(self.next_request, getattr(self.account, "_us_retry_at", 0)) - time.monotonic()
                    if self.stop_event.wait(max(0, delay)):
                        raise RuntimeError("History loading stopped.")
                    if progress:
                        progress(f"Loading account history · page {page}")
                    params = {"limit": 100, "sortOrder": "SORT_ORDER_DESCENDING",
                              "types": ["ACTIVITY_TYPE_TRADE", "ACTIVITY_TYPE_POSITION_RESOLUTION"]}
                    if cursor:
                        params["cursor"] = cursor
                    self.next_request = time.monotonic() + 1.25
                    try:
                        response = client.portfolio.activities(params)
                    except Exception as exc:
                        code = getattr(exc, "status_code", None)
                        if code == 429:
                            self.next_request = time.monotonic() + 30
                            raise RuntimeError("Polymarket rate limited history. Wait briefly, then Refresh; previous results are retained.") from None
                        raise RuntimeError(f"US history request failed ({code or type(exc).__name__}).") from None
                    activities = response.get("activities")
                    if not isinstance(activities, list):
                        raise ValueError("Polymarket returned an incomplete activity history.")
                    times = []
                    for activity in activities:
                        payload = activity.get("trade") or activity.get("positionResolution") or {}
                        event_ms = timestamp(payload.get("createTime") or payload.get("updateTime"))
                        if event_ms:
                            times.append(event_ms)
                        normalized = normalize_activity(activity)
                        if normalized:
                            with self.lock:
                                if self.events.get(normalized["id"]) != normalized:
                                    self.events[normalized["id"]] = normalized
                                    self.revision += 1
                    next_cursor = response.get("nextCursor") or ""
                    if response.get("eof") or (not next_cursor and not activities):
                        self.coverage_start = 0
                        break
                    if times and min(times) <= start_ms:
                        self.coverage_start = min(self.coverage_start, min(times))
                        break
                    if not next_cursor or next_cursor == cursor:
                        raise ValueError("Polymarket history pagination stopped before the requested range was complete.")
                    cursor = next_cursor
                else:
                    raise ValueError("History exceeds 100,000 activities; select a shorter range.")
                self.last_read = time.monotonic()
                self.cache_path.parent.mkdir(parents=True, exist_ok=True)
                self.cache_path.touch(mode=0o600, exist_ok=True)
                self.cache_path.write_text(json.dumps({"version": 1, "coverage_start": self.coverage_start, "events": self.events_snapshot()}))
                self.cache_path.chmod(0o600)
            finally:
                if owned:
                    client.close()
        with self.account.lock:
            position_data = self.account._us_data.get("positions")
            raw_positions = (position_data or {}).get("positions", {})
            positions = tuple(raw_positions.values())
        report = performance_report(self.events_snapshot(), start_ms, end_ms, positions)
        if position_data is None:
            report["metrics"]["unrealized_pnl"] = None
            report["warnings"].append("Current open-position marks are unavailable.")
        return report
