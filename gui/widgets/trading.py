from __future__ import annotations

import html
import math

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QGridLayout,
    QHBoxLayout, QLabel, QPushButton, QSizePolicy, QSpinBox, QVBoxLayout, QWidget,
)

from trading import AccountSnapshot, TradePreview


class TradingPanel(QWidget):
    preview_requested = Signal(dict)
    submit_requested = Signal()
    emergency_requested = Signal()
    quick_requested = Signal(str, str, float)

    def __init__(self) -> None:
        super().__init__()
        self.account_cash: float | None = None
        self.current_scenario = None
        self._last_price: float | None = None
        self._quick_state = (set(), {}, set(), False, False, "Waiting for live quotes", None)
        self.outcome = QComboBox()
        self.outcome.addItems(["Up", "Down"])
        self.execution_mode = QComboBox()
        self.execution_mode.addItem("PAPER")
        self.side = QComboBox()
        self.side.addItems(["BUY", "SELL"])
        self.sizing = QComboBox()
        self.sizing.addItems(["Amount ($)", "Shares"])
        self.amount = self._spin(0.0, 100_000_000.0, 10.0, 2)
        self.amount.setPrefix("$")
        self.quantity = self._spin(0.0001, 100_000_000.0, 10.0, 4)
        self.quantity.hide()
        self.limit_price = self._spin(0.0, 1.0, 0.50, 3)
        self.follow_price = QCheckBox("Use live price")
        self.follow_price.setChecked(True)
        self.estimated_probability = self._spin(0.0, 1.0, 0.50, 4)
        self.follow_model = QCheckBox("Use model probability")
        self.follow_model.setChecked(True)
        self.bankroll = self._spin(0.0, 100_000_000.0, 0.0, 2)
        self.slippage = self._spin(0.0, 1.0, 0.0, 4)
        self.safety_margin = self._spin(0.0, 1.0, 0.0, 4)
        self.kelly = self._spin(0.0, 1.0, 0.25, 2)
        self.max_exposure = self._spin(0.0, 100_000_000.0, 100.0, 2)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)
        self.mode_notice = QLabel("Paper trading")
        self.mode_notice.setWordWrap(True)
        self.account = QLabel("Cash unavailable · enter an amount to preview")
        self.account.setWordWrap(True)
        self.account.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(self.account)
        self.account_status = QLabel()
        self.account_status.setWordWrap(True)
        self.account_status.setFixedHeight(self.account_status.fontMetrics().height() * 2 + 4)
        layout.addWidget(self.account_status)
        execution_row = QHBoxLayout()
        execution_row.addWidget(QLabel("Trading mode"))
        execution_row.addWidget(self.execution_mode, 1)
        layout.addLayout(execution_row)
        layout.addWidget(self.mode_notice)

        self.quick_live_armed = QCheckBox("Arm one-click LIVE orders")
        self.quick_live_armed.setToolTip("While armed, quick and amount buy/sell buttons submit real orders immediately.")
        self.quick_live_armed.hide()
        self.quick_live_armed.toggled.connect(self._refresh_quick_buttons)
        layout.addWidget(self.quick_live_armed)
        self.quick_slippage = QSpinBox()
        self.quick_slippage.setRange(0, 10)
        self.quick_slippage.setValue(3)
        self.quick_slippage.setSuffix(" ticks")
        self.quick_slippage.setToolTip(
            "Maximum adverse price movement from the quote at submission. "
            "Higher values can improve fills but allow a worse price. Applies to live buys and sells."
        )
        slippage_row = QHBoxLayout()
        slippage_row.addWidget(QLabel("Live slippage limit"))
        slippage_row.addWidget(self.quick_slippage, 1)
        layout.addLayout(slippage_row)
        self.positions = QLabel("UP 0 shares · DOWN 0 shares")
        self.positions.setWordWrap(True)
        layout.addWidget(self.positions)
        quick_orders = QGridLayout()
        self.quick_buy_buttons: dict[tuple[str, float], QPushButton] = {}
        self.quick_sell_buttons: dict[str, QPushButton] = {}
        for column, outcome in enumerate(("Up", "Down")):
            color = "#55d187" if outcome == "Up" else "#ff6b78"
            for row, amount in enumerate((1.0, 2.0, 5.0)):
                button = QPushButton(f"Buy ${amount:g} {outcome.upper()}")
                button.setStyleSheet(self._quick_style(color))
                button.setToolTip(f"Buy ${amount:g} notional; fees apply. LIVE submits immediately when armed.")
                button.setEnabled(False)
                button.clicked.connect(
                    lambda checked=False, selected=outcome, dollars=amount:
                    self._emit_quick("BUY", selected, dollars)
                )
                quick_orders.addWidget(button, row, column)
                self.quick_buy_buttons[(outcome, amount)] = button
            sell = QPushButton(f"Sell all {outcome.upper()}")
            sell.setStyleSheet(self._quick_style(color))
            sell.setEnabled(False)
            sell.clicked.connect(
                lambda checked=False, selected=outcome: self._emit_quick("SELL", selected, 0.0)
            )
            quick_orders.addWidget(sell, 3, column)
            self.quick_sell_buttons[outcome] = sell
        layout.addLayout(quick_orders)
        self.quick_status = QLabel("Waiting for live quotes")
        self.quick_status.setWordWrap(True)
        layout.addWidget(self.quick_status)

        self.custom = QWidget()
        custom_layout = QVBoxLayout(self.custom)
        custom_layout.setContentsMargins(0, 0, 0, 0)
        selectors = QGridLayout()
        selectors.addWidget(QLabel("Order"), 0, 0)
        selectors.addWidget(self.side, 0, 1)
        custom_layout.addLayout(selectors)
        outcome_row = QHBoxLayout()
        outcome_row.addWidget(QLabel("Amount side"))
        outcome_row.addWidget(self.outcome, 1)
        layout.addLayout(outcome_row)
        size_row = QHBoxLayout()
        size_row.addWidget(self.sizing)
        size_row.addWidget(self.amount, 1)
        size_row.addWidget(self.quantity, 1)
        self.amount_buy_button = QPushButton("Buy UP")
        self.amount_buy_button.setStyleSheet(self._quick_style("#55d187"))
        self.amount_buy_button.setEnabled(False)
        self.amount_buy_button.setToolTip("Buy this USD trade amount at market; fees apply. LIVE submits immediately while armed.")
        self.amount_buy_button.clicked.connect(
            lambda: self._emit_quick("BUY", self.outcome.currentText(), self.amount.value())
        )
        size_row.addWidget(self.amount_buy_button)
        layout.addLayout(size_row)
        quick = QHBoxLayout()
        self.quick_buttons = []
        for text, fraction in (("25%", .25), ("50%", .5), ("Max", 1.0)):
            button = QPushButton(text)
            button.setEnabled(False)
            button.clicked.connect(lambda checked=False, value=fraction: self._use_fraction(value))
            quick.addWidget(button)
            self.quick_buttons.append(button)
        self.use_balance_button = self.quick_buttons[-1]
        layout.addLayout(quick)
        self.funds_notice = QLabel("Manual amount · balance not connected")
        self.funds_notice.setWordWrap(True)
        custom_layout.addWidget(self.funds_notice)
        price_row = QHBoxLayout()
        price_row.addWidget(QLabel("Limit price"))
        price_row.addWidget(self.limit_price, 1)
        price_row.addWidget(self.follow_price)
        custom_layout.addLayout(price_row)

        self.scenario = QLabel("Waiting for live quotes…")
        self.scenario.setWordWrap(True)
        layout.addWidget(self.scenario)
        self.position_exit = QLabel("<b>Your position</b> · waiting for account")
        self.position_exit.setWordWrap(True)
        layout.addWidget(self.position_exit)
        self.last_buy = QLabel()
        self.last_buy.setWordWrap(True)
        self.last_buy.hide()
        layout.addWidget(self.last_buy)
        self.scenario_details = QLabel()
        self.scenario_details.setWordWrap(True)
        layout.addWidget(self.scenario_details)
        self.load_scenario_button = QPushButton("Preview this amount")
        self.load_scenario_button.setEnabled(False)
        self.preview_button = self.load_scenario_button
        self.submit_button = QPushButton("Confirm paper order")
        self.submit_button.setEnabled(False)
        self.results = QLabel("")
        self.results.setWordWrap(True)
        custom_layout.addWidget(self.preview_button)
        custom_layout.addWidget(self.results)
        custom_layout.addWidget(self.submit_button)

        advanced_button = QPushButton("Advanced ▸")
        advanced_button.setCheckable(True)
        self.advanced = QWidget()
        advanced = QFormLayout(self.advanced)
        advanced.setContentsMargins(0, 0, 0, 0)
        advanced.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        for caption, widget in (
            ("UP probability", self.estimated_probability),
            ("", self.follow_model), ("Manual bankroll", self.bankroll),
            ("Slippage/share", self.slippage), ("Safety margin", self.safety_margin),
            ("Kelly multiplier", self.kelly), ("Max exposure", self.max_exposure),
        ):
            advanced.addRow(caption, widget)
        self.advanced.hide()
        advanced_button.toggled.connect(self.advanced.setVisible)
        advanced_button.toggled.connect(
            lambda shown: advanced_button.setText("Advanced ▾" if shown else "Advanced ▸")
        )
        custom_layout.addWidget(advanced_button)
        custom_layout.addWidget(self.advanced)
        self.custom_toggle = QPushButton("Custom order ▸")
        self.custom_toggle.setCheckable(True)
        self.custom_toggle.toggled.connect(self.custom.setVisible)
        self.custom_toggle.toggled.connect(
            lambda shown: self.custom_toggle.setText("Custom order ▾" if shown else "Custom order ▸")
        )
        self.custom.hide()
        layout.addWidget(self.custom_toggle)
        layout.addWidget(self.custom)
        self.emergency_button = QPushButton("Stop paper trading")
        self.emergency_button.setObjectName("emergency")
        layout.addWidget(self.emergency_button)
        layout.addStretch()
        self.preview_button.clicked.connect(self._request_preview)
        self.submit_button.clicked.connect(self.submit_requested)
        self.emergency_button.clicked.connect(self.emergency_requested)
        self.sizing.currentIndexChanged.connect(self._sizing_changed)
        self.execution_mode.currentTextChanged.connect(self._execution_changed)
        self.side.currentTextChanged.connect(self._side_changed)
        self.amount.valueChanged.connect(self._invalidate_preview)
        self.outcome.currentTextChanged.connect(self._invalidate_preview)
        self.amount.valueChanged.connect(self._refresh_quick_buttons)
        self.outcome.currentTextChanged.connect(self._refresh_quick_buttons)
        for spin in (self.amount, self.quantity, self.limit_price):
            spin.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    @staticmethod
    def _quick_style(color: str) -> str:
        return (
            f"QPushButton {{color:{color};font-weight:600;}}"
            "QPushButton:disabled {color:#59636f;background:#10161e;border-color:#1c2530;}"
        )

    @staticmethod
    def _spin(minimum: float, maximum: float, value: float, decimals: int) -> QDoubleSpinBox:
        spin = QDoubleSpinBox()
        spin.setRange(minimum, maximum)
        spin.setDecimals(decimals)
        spin.setValue(value)
        spin.setMinimumWidth(0)
        return spin

    @staticmethod
    def _signed(value: float, suffix: str = "") -> str:
        color = "#55d187" if value >= 0 else "#ff6b78"
        return f'<span style="color:{color}">{value:+,.2f}{suffix}</span>'

    def _sizing_changed(self, index: int) -> None:
        self.amount.setVisible(index == 0)
        self.quantity.setVisible(index == 1)
        self.preview_button.setText("Preview this amount" if index == 0 else "Preview shares")
        self.submit_button.setEnabled(False)
        self._refresh_quick_buttons()

    def _side_changed(self, side: str) -> None:
        if side == "SELL":
            self.sizing.setCurrentIndex(1)
        self.submit_button.setEnabled(False)

    def _invalidate_preview(self, *_arguments) -> None:
        self.current_scenario = None
        self.submit_button.setEnabled(False)

    def _execution_changed(self, mode: str) -> None:
        self.reset_quick_arming()
        self.quick_live_armed.setVisible(mode == "LIVE")
        self.mode_notice.setText("LIVE · quick buttons use real funds" if mode == "LIVE" else "Paper trading")
        self.submit_button.setText("Confirm live order" if mode == "LIVE" else "Confirm paper order")
        self.emergency_button.setText("Stop trading" if mode == "LIVE" else "Stop paper trading")
        self.submit_button.setEnabled(False)
        self._refresh_quick_buttons()

    def reset_quick_arming(self) -> None:
        self.quick_live_armed.setChecked(False)

    def _emit_quick(self, action: str, outcome: str, amount: float) -> None:
        self.outcome.setCurrentText(outcome)
        if action == "BUY":
            self.side.setCurrentText("BUY")
            self.sizing.setCurrentIndex(0)
            self.amount.setValue(amount)
        self.quick_requested.emit(action, outcome, amount)

    def update_quick_state(
        self, held_sides: set[str], quantities: dict[str, float], blocked_sides: set[str],
        ready: bool, busy: bool, reason: str = "", available_cash: float | None = None,
    ) -> None:
        self._quick_state = (set(held_sides), dict(quantities), set(blocked_sides),
                             ready, busy, reason, available_cash)
        self._refresh_quick_buttons()

    def _refresh_quick_buttons(self, *_arguments) -> None:
        held, quantities, blocked, ready, busy, reason, cash = self._quick_state
        live = self.execution_mode.currentText() == "LIVE"
        armed = not live or self.quick_live_armed.isChecked()
        for (outcome, amount), button in self.quick_buy_buttons.items():
            opposite_held = bool(held - {outcome})
            button.setEnabled(
                ready and not busy and armed and outcome not in blocked and not opposite_held
                and cash is not None and cash >= amount
            )
        for outcome, button in self.quick_sell_buttons.items():
            button.setEnabled(
                ready and not busy and armed and quantities.get(outcome, 0) > 0
                and outcome not in blocked
            )
        selected = self.outcome.currentText()
        if self.amount_buy_button.text() != f"Buy {selected.upper()}":
            self.amount_buy_button.setText(f"Buy {selected.upper()}")
            self.amount_buy_button.setStyleSheet(self._quick_style(
                "#55d187" if selected == "Up" else "#ff6b78"
            ))
        self.amount_buy_button.setEnabled(
            self.sizing.currentIndex() == 0 and self.amount.value() >= .01
            and ready and not busy and armed and selected not in blocked and not (held - {selected})
            and cash is not None and self.amount.value() <= cash
        )
        self.positions.setText(
            f'<span style="color:#55d187">UP {max(0.0, quantities.get("Up", 0)):,.2f} shares</span> · '
            f'<span style="color:#ff6b78">DOWN {max(0.0, quantities.get("Down", 0)):,.2f} shares</span>'
        )
        self.quick_status.setText(
            "Order in progress…" if busy else "Arm above to enable live quick orders" if live and not armed
            else f"Buying power ${cash:,.2f} · use the amount button for buys below $1"
            if ready and cash is not None and .01 <= cash < 1 and not held
            else "No buying power available" if ready and cash is not None and cash < .01 and not held
            else reason or "Quick orders ready"
        )

    def _request_preview(self) -> None:
        self.custom_toggle.setChecked(True)
        if self.sizing.currentIndex() == 0 and self.side.currentText() == "BUY":
            if self.current_scenario is None or self.current_scenario.shares <= 0:
                self.clear_preview("Wait for a live quote for this amount.")
                return
            self.quantity.setValue(math.floor(self.current_scenario.shares * 10_000) / 10_000)
            if self.follow_price.isChecked() and math.isfinite(self.current_scenario.worst_price):
                self.limit_price.setValue(self.current_scenario.worst_price)
        self.preview_requested.emit({
            "outcome": self.outcome.currentText(), "execution_mode": self.execution_mode.currentText(),
            "side": self.side.currentText(), "quantity": self.quantity.value(),
            "limit_price": self.limit_price.value(), "probability_up": self.estimated_probability.value(),
            "use_model_probability": self.follow_model.isChecked(),
            "bankroll": self.account_cash if self.account_cash is not None else self.bankroll.value(),
            "slippage": self.slippage.value(), "safety_margin": self.safety_margin.value(),
            "kelly": self.kelly.value(), "max_exposure": self.max_exposure.value(),
        })

    def enable_live(self) -> None:
        if self.execution_mode.findText("LIVE") < 0:
            self.execution_mode.addItem("LIVE")

    def set_market_price(self, price: float | None) -> None:
        self._last_price = price
        if self.follow_price.isChecked() and price is not None and 0 <= price <= 1:
            self.limit_price.setValue(price)

    def set_model_probability(self, probability: float | None) -> None:
        if self.follow_model.isChecked() and probability is not None:
            self.estimated_probability.blockSignals(True)
            self.estimated_probability.setValue(probability)
            self.estimated_probability.blockSignals(False)

    def update_account(self, snapshot: AccountSnapshot) -> None:
        self.account_cash = (snapshot.buying_power if snapshot.buying_power is not None
                             else snapshot.cash_balance)
        simulated = snapshot.status == "Simulated" or "simulated" in snapshot.error.lower()
        cash_label = "Paper cash" if simulated else "Available cash"
        cash = "Unavailable" if snapshot.cash_balance is None else f"${snapshot.cash_balance:,.2f}"
        positions = "—" if snapshot.portfolio_value is None else f"${snapshot.portfolio_value:,.2f}"
        status = html.escape(snapshot.error)
        self.account.setText(
            f'<span style="color:#8f9baa">{cash_label}</span><br>'
            f'<span style="font-size:20px;font-weight:600">{cash}</span>'
            f'<br><span style="color:#8f9baa">Buying power '
            f'{"—" if self.account_cash is None else f"${self.account_cash:,.2f}"} · Positions {positions}</span>'
        )
        self.account.setToolTip(status)
        venue = getattr(snapshot, "venue", "")
        venue_status = getattr(snapshot, "status", "")
        if snapshot.error and snapshot.cash_balance is not None:
            state = (
                "Authentication error" if "auth" in venue_status.lower()
                else "Rate limited" if "429" in snapshot.error or "rate limit" in snapshot.error.lower()
                else "Reconnecting"
            )
            self.account_status.setText(f"{state} · showing last known balance")
        else:
            self.account_status.setText(f"{venue} · {venue_status}".strip(" ·"))
        self.account_status.setToolTip(snapshot.error)
        self.funds_notice.setText(
            (f"{venue} · {venue_status}\n" if venue or venue_status else "")
            + (f"{cash_label} ${snapshot.cash_balance:,.2f}" if snapshot.cash_balance is not None
               else "Manual amount · cash balance unavailable")
            + (f"\n{snapshot.error}" if snapshot.error else "")
        )
        for button in self.quick_buttons:
            button.setEnabled(self.account_cash is not None and self.account_cash > 0)

    def scenario_budget(self) -> float:
        if self.sizing.currentIndex() == 0:
            return self.amount.value()
        price = self._last_price if self._last_price is not None else self.limit_price.value()
        return self.quantity.value() * price

    def show_budget_scenario(self, scenario, probability_available: bool, funds_source: str) -> None:
        self.current_scenario = scenario
        self.load_scenario_button.setEnabled(scenario.shares > 0 or self.side.currentText() == "SELL")
        if self.side.currentText() == "SELL":
            self.scenario.setText("Sell uses current bids. Preview to see fees and proceeds.")
            self.scenario_details.clear()
            return
        expected = (
            f"<br>Model expected P/L {self._signed(scenario.expected_profit, ' USD')}"
            if probability_available and math.isfinite(scenario.expected_profit) else ""
        )
        self.scenario.setText(
            f"<b>Profit if {self.outcome.currentText()} wins</b> "
            f"{self._signed(scenario.profit_if_win, ' USD')}"
        )
        self.scenario_details.setText(
            f"Max loss <span style='color:#ff6b78'>−${scenario.loss_if_lose:,.2f}</span><br>"
            f"<span style='color:#8f9baa'>{scenario.shares:,.2f} shares · "
            f"avg {scenario.average_price:.3f} · fees ${scenario.fees:,.3f}</span>"
            + expected
            + (f"<br>Unspent ${scenario.unspent:,.2f} · limited by live depth" if not scenario.full_budget_executable else "")
        )

    def clear_budget_scenario(self, message: str) -> None:
        self.current_scenario = None
        self.scenario.setText(message.replace("All-in return scenario", "Return estimate"))
        self.scenario_details.clear()
        self.load_scenario_button.setEnabled(self.side.currentText() == "SELL")

    def show_position_exit(self, value: dict) -> None:
        status = value.get("status", "unavailable")
        reason = value.get("reason", "")
        estimate = value.get("estimate")
        if status == "flat":
            self.position_exit.setText("<b>Your position</b> · no open position")
            self.position_exit.setToolTip(reason)
            return
        quantity = value.get("quantity", getattr(estimate, "filled_shares", None))
        outcome = html.escape(str(value.get("outcome", ""))).upper()
        entry_price = value.get("entry_price")
        entry_known = entry_price is not None and math.isfinite(entry_price)
        entry_text = f"Bought at ${entry_price:.4f}/share" if entry_known else "Entry price unavailable"
        holding = f"{quantity:,.2f} {outcome}" if quantity is not None and outcome else ""
        entry_line = f"{holding} · {entry_text}" if holding else entry_text
        entry_tip = (
            f"Average execution price: ${entry_price:.4f}/share (excludes fees).\n"
            "Remaining cost basis includes entry fees.\n" if entry_known else ""
        )
        if status != "position" or estimate is None:
            self.position_exit.setText(
                f'<b>Your position</b> · estimate unavailable<br>'
                f'<span style="color:#8f9baa">{entry_line}</span>'
            )
            self.position_exit.setToolTip(entry_tip + (reason or "Waiting for position and executable bids."))
            return
        profit = estimate.profit
        returned = estimate.return_fraction
        if not math.isfinite(profit):
            self.position_exit.setText(
                f'<b>Your position</b> · no executable bid<br>'
                f'<span style="color:#8f9baa">{entry_line}</span>'
            )
            self.position_exit.setToolTip(entry_tip + (reason or "No live bid depth is available."))
            return
        color = "#55d187" if profit >= 0 else "#ff6b78"
        decimals = 4 if 0 < abs(profit) < .01 else 2
        profit_text = f"{'+' if profit >= 0 else '−'}${abs(profit):,.{decimals}f}"
        return_text = f" ({returned:+.2%})" if math.isfinite(returned) else " (return unavailable)"
        partial = not estimate.complete
        description = (
            f"Partial exit · {estimate.filled_shares:,.2f}/{quantity:,.2f} {outcome}"
            if partial else f"{quantity:,.2f} {outcome} · sell now (est.)"
        )
        if value.get("paper"):
            description = "Paper · " + description
        self.position_exit.setText(
            f'<b>Your position</b> <span style="color:{color}">{profit_text}{return_text}</span><br>'
            f'<span style="color:#8f9baa">{description} · {entry_text}<br>'
            f'Net proceeds ${estimate.net_proceeds:,.4f}</span>'
        )
        cost_basis = value.get("cost_basis")
        basis_text = "Unavailable" if cost_basis is None else f"${cost_basis:,.4f}"
        self.position_exit.setToolTip(
            entry_tip + f"Remaining cost basis: {basis_text}\n"
            f"Estimated sell fees: ${estimate.fees:,.4f}\n"
            f"Executable shares: {estimate.filled_shares:,.4f} of {quantity:,.4f}\n"
            + ("P/L applies only to the executable shares.\n" if partial else "")
            + reason
        )

    def show_last_buy(self, value: dict | None) -> None:
        self.last_buy.setVisible(value is not None)
        if value is None:
            self.last_buy.clear()
            return
        prefix = "Last paper buy" if value.get("paper") else "Last buy"
        if value.get("previous_market"):
            prefix += " (previous market)"
        self.last_buy.setText(
            f'<b>{prefix}</b> {html.escape(value["outcome"].upper())} · '
            f'${value["price"]:.4f}/share · {value["quantity"]:,.4f} shares'
        )
        self.last_buy.setToolTip(
            f'{value.get("time", "")}\n{value.get("market", "")}\n'
            'Actual last purchase price, excluding fees. This is a trade record, not an open position.'
        )

    def _use_fraction(self, fraction: float) -> None:
        if self.account_cash is None:
            return
        self.sizing.setCurrentIndex(0)
        self.amount.setValue(math.floor(self.account_cash * fraction * 100) / 100)

    def _use_balance(self) -> None:
        self._use_fraction(1.0)

    def _load_scenario(self) -> None:
        self._request_preview()

    def show_preview(self, preview: TradePreview) -> None:
        self.custom_toggle.setChecked(True)
        analytics = preview.analytics
        self.results.setText(
            f"<b>Preview</b> {preview.filled_quantity:,.2f} {preview.outcome} @ {preview.execution_price:.3f}<br>"
            f"Fees ${preview.total_fee:,.3f} · expected P/L {self._signed(analytics.expected_profit, ' USD')}"
            + (f"<br>{html.escape(preview.warning)}" if preview.warning else "")
        )
        self.submit_button.setEnabled(preview.complete)

    def clear_preview(self, message: str) -> None:
        self.results.setText(message)
        self.submit_button.setEnabled(False)
