from __future__ import annotations

from dataclasses import dataclass
import math
import threading
from typing import Any

import btc_quant_core as core

from market_data.models import MarketInfo
from storage import Database


@dataclass(frozen=True)
class TradePreview:
    market_id: str
    outcome: str
    side: str
    quantity: float
    limit_price: float
    execution_price: float
    filled_quantity: float
    complete: bool
    total_fee: float
    analytics: Any
    warning: str


class PaperBroker:
    def __init__(self, database: Database, bankroll: float = 1_000.0) -> None:
        self.database = database
        self.bankroll = bankroll
        self.initial_funds = bankroll
        self.lock = threading.RLock()
        self.emergency_stopped = False

    @property
    def cash_balance(self) -> float:
        cash = self.initial_funds
        for trade in self.database.paper_trades():
            if trade["status"] == "settled":
                cash += trade["pnl"] or 0.0
            elif trade["status"] == "open":
                direction = -1 if trade["side"] == "BUY" else 1
                cash += direction * trade["quantity"] * trade["price"] - trade["fee"]
        return cash

    def positions(self, market_id: str) -> dict[str, float]:
        quantities = {"Up": 0.0, "Down": 0.0}
        for trade in self.database.paper_trades():
            if trade["market_id"] == market_id and trade["status"] == "open":
                direction = 1 if trade["side"] == "BUY" else -1
                quantities[trade["outcome"]] += direction * trade["quantity"]
        return quantities

    def position_costs(self, market_id: str, include_fees: bool = True) -> dict[str, float]:
        quantities, costs = {"Up": 0.0, "Down": 0.0}, {"Up": 0.0, "Down": 0.0}
        for trade in self.database.paper_trades():
            if trade["market_id"] != market_id or trade["status"] != "open":
                continue
            side, quantity = trade["outcome"], trade["quantity"]
            if trade["side"] == "BUY":
                quantities[side] += quantity
                costs[side] += quantity * trade["price"] + (trade["fee"] if include_fees else 0)
            elif quantities[side] > 1e-8:
                costs[side] *= max(0.0, 1 - quantity / quantities[side])
                quantities[side] = max(0.0, quantities[side] - quantity)
        return costs

    def position_entry_prices(self, market_id: str) -> dict[str, float | None]:
        quantities = self.positions(market_id)
        principal = self.position_costs(market_id, include_fees=False)
        return {side: principal[side] / quantity if quantity > 1e-8 else None
                for side, quantity in quantities.items()}

    def preview(
        self,
        market: MarketInfo,
        outcome: str,
        side: str,
        quantity: float,
        limit_price: float,
        probability_up: float,
        order_book: core.OrderBook,
        slippage_assumption: float,
        kelly_multiplier: float,
        maximum_exposure: float,
        safety_margin: float = 0.0,
    ) -> TradePreview:
        if self.emergency_stopped:
            raise RuntimeError("paper trading is emergency-stopped")
        if outcome not in market.outcomes or side not in ("BUY", "SELL"):
            raise ValueError("invalid outcome or side")
        if quantity <= 0 or not 0 <= limit_price <= 1 or not 0 <= safety_margin <= 1:
            raise ValueError("quantity must be positive and limit price must be in [0, 1]")
        estimate = order_book.estimate_execution(side == "BUY", quantity)
        execution_price = estimate.average_price
        price_ok = estimate.complete and (
            execution_price <= limit_price if side == "BUY" else execution_price >= limit_price
        )
        probability = probability_up if outcome == "Up" else 1.0 - probability_up
        safe_execution_price = execution_price if math.isfinite(execution_price) else limit_price
        risk_probability = probability if side == "BUY" else 1.0 - probability
        risk_probability = max(0.0, risk_probability - safety_margin)
        risk_price = safe_execution_price if side == "BUY" else 1.0 - safe_execution_price
        fee_rate = market.fee_rate or 0.0
        analytics = core.analyze_trade(
            risk_probability,
            risk_price,
            quantity,
            fee_rate,
            max(slippage_assumption, estimate.slippage if estimate.complete else 0.0),
            self.bankroll,
            kelly_multiplier,
            maximum_exposure,
        )
        warning = ""
        if market.fee_rate is None:
            warning = "Fee schedule unavailable; preview assumes zero fee."
        if not estimate.complete:
            warning = "Insufficient displayed depth."
        elif not price_ok:
            warning = "Estimated execution violates the limit price."
        return TradePreview(
            market.market_id, outcome, side, quantity, limit_price, execution_price,
            estimate.filled_size, bool(price_ok), analytics.fee_per_share * quantity,
            analytics, warning,
        )

    def submit(self, preview: TradePreview, confirmed: bool) -> int:
        if not confirmed:
            raise ValueError("explicit confirmation is required")
        if self.emergency_stopped or not preview.complete:
            raise RuntimeError(preview.warning or "trade cannot be submitted")
        if (preview.outcome not in ("Up", "Down") or preview.side not in ("BUY", "SELL")
                or not math.isfinite(preview.quantity) or preview.quantity <= 0
                or not math.isfinite(preview.execution_price) or not 0 <= preview.execution_price <= 1
                or not math.isfinite(preview.total_fee) or preview.total_fee < 0):
            raise ValueError("invalid paper trade")
        with self.lock:
            held = self.positions(preview.market_id)
            if preview.side == "BUY":
                opposite = "Down" if preview.outcome == "Up" else "Up"
                if held[opposite] > 1e-8:
                    raise ValueError(f"Sell all {opposite} before buying {preview.outcome}.")
                if preview.quantity * preview.execution_price + preview.total_fee > self.cash_balance + 1e-8:
                    raise ValueError("Insufficient paper cash.")
            elif preview.quantity > held[preview.outcome] + 1e-8:
                raise ValueError("Cannot sell more shares than held.")
            return self.database.add_paper_trade(
                preview.market_id, preview.outcome, preview.side, preview.quantity,
                preview.execution_price, preview.total_fee,
            )

    def quick_trade(
        self, market: MarketInfo, outcome: str, side: str, budget: float,
        order_book: core.OrderBook,
    ) -> int:
        with self.lock:
            if side == "BUY":
                if not math.isfinite(budget) or budget <= 0:
                    raise ValueError("Buy amount must be positive.")
                if budget > self.cash_balance + 1e-8:
                    raise ValueError("Insufficient paper cash.")
                scenario = core.analyze_budget(
                    budget, math.nan, list(order_book.snapshot(10_000).asks), market.fee_rate or 0.0,
                )
                quantity = scenario.shares
                if quantity <= 0:
                    raise ValueError("No live ask depth available.")
                limit = scenario.worst_price
            elif side == "SELL":
                quantity = self.positions(market.market_id).get(outcome, 0.0)
                if quantity <= 1e-8:
                    raise ValueError(f"No {outcome} shares to sell.")
                limit = 0.0
            else:
                raise ValueError("Invalid order side.")
            preview = self.preview(
                market, outcome, side, quantity, limit, 0.5, order_book,
                0.0, 0.0, 0.0,
            )
            if side == "BUY":
                cost = preview.quantity * preview.execution_price + preview.total_fee
                if cost > budget:
                    preview = self.preview(
                        market, outcome, side, quantity * budget / cost * (1 - 1e-10),
                        limit, 0.5, order_book, 0.0, 0.0, 0.0,
                    )
            return self.submit(preview, confirmed=True)

    def emergency_stop(self) -> None:
        self.emergency_stopped = True

    def resume(self) -> None:
        self.emergency_stopped = False

    def performance(self, marks: dict[tuple[str, str], float] | None = None) -> dict[str, Any]:
        marks = marks or {}
        trades = self.database.paper_trades()
        realized = sum(row["pnl"] or 0.0 for row in trades if row["status"] == "settled")
        unrealized = 0.0
        settled_pnls = [row["pnl"] for row in trades if row["status"] == "settled"]
        for row in trades:
            if row["status"] != "open":
                continue
            mark = marks.get((row["market_id"], row["outcome"]))
            if mark is None:
                continue
            direction = 1.0 if row["side"] == "BUY" else -1.0
            unrealized += direction * row["quantity"] * (mark - row["price"]) - row["fee"]
        wins = sum(pnl > 0 for pnl in settled_pnls)
        gross_profit = sum(max(0.0, pnl) for pnl in settled_pnls)
        gross_loss = -sum(min(0.0, pnl) for pnl in settled_pnls)
        equity = 0.0
        peak = 0.0
        max_drawdown = 0.0
        curve = []
        for pnl in settled_pnls:
            equity += pnl
            peak = max(peak, equity)
            max_drawdown = max(max_drawdown, peak - equity)
            curve.append(equity)
        return {
            "trades": trades,
            "realized_pnl": realized,
            "unrealized_pnl": unrealized,
            "win_rate": wins / len(settled_pnls) if settled_pnls else 0.0,
            "average_return": sum(settled_pnls) / len(settled_pnls) if settled_pnls else 0.0,
            "profit_factor": gross_profit / gross_loss if gross_loss else float("inf") if gross_profit else 0.0,
            "max_drawdown": max_drawdown,
            "equity_curve": curve,
        }
