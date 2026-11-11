from __future__ import annotations

import math
import os
import threading
import time
from datetime import datetime
from dataclasses import replace
from pathlib import Path

import btc_quant_core as core
import pyqtgraph as pg
from PySide6.QtCore import QByteArray, QSettings, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QDockWidget, QInputDialog, QLineEdit, QMainWindow, QMessageBox,
    QScrollArea, QSizePolicy,
)

from config import configure_environment

from market_data.models import MetricView
from market_data.service import MarketDataService, TerminalSnapshot
from trading import AccountService, LiveOrderGateway, PaperBroker, TradePreview
from trading.quick import USOrderGateway
from trading.history import USPerformanceService
from trading.positions import entry_levels

from .charts.terminal_charts import TerminalCharts
from .charts.buy_percent import BuyPercentChart
from .inspectors.calculation import CalculationInspector
from .widgets.orderbook import OrderBookPanel
from .widgets.overview import OverviewPanel
from .widgets.performance import PerformancePanel
from .widgets.position_border import PositionBorder
from .widgets.replay import ReplayPanel
from .widgets.trading import TradingPanel


class MainWindow(QMainWindow):
    LAYOUT_VERSION = 5
    quick_updated = Signal(object)
    history_updated = Signal(object)

    def __init__(
        self,
        mode: str | None = None,
        database_path: str = "data/terminal.db",
    ) -> None:
        super().__init__()
        configure_environment()
        self.mode = mode or os.getenv("BTCQ_MODE", "live")
        self.setWindowTitle(f"Polymarket BTC Quant Terminal — {self.mode.upper()} / PAPER")
        self.resize(1500, 940)
        self.setMinimumSize(960, 620)
        self.setDockOptions(
            QMainWindow.DockOption.AllowNestedDocks
            | QMainWindow.DockOption.AllowTabbedDocks
        )
        pg.setConfigOptions(antialias=False, background="#0c1117", foreground="#b8c2cc")

        minutes = int(os.getenv("BTCQ_MARKET_MINUTES", "5"))
        self.service = MarketDataService(self.mode, database_path, market_minutes=minutes)
        venue = "Polymarket US" if self.service.venue == "us" else "Polymarket"
        self.setWindowTitle(f"{venue} BTC Terminal — {self.mode.upper()} / PAPER")
        self.broker = PaperBroker(self.service.database)
        self.live_gateway = LiveOrderGateway()
        self.account_service = AccountService(self.mode, self.live_gateway, self.broker.bankroll)
        self.us_gateway = USOrderGateway(self.account_service)
        self.quick_busy = False
        self.quick_message = ""
        self.quick_thread: threading.Thread | None = None
        self.quick_stop = threading.Event()
        self.quick_market_id = ""
        self.history_service = USPerformanceService(self.account_service, Path(database_path).parent)
        self.history_thread: threading.Thread | None = None
        self.history_pending = None
        self.history_serial = 0
        self.last_history_request = 0.0
        self.trade_events_key = None
        self.trade_events = ()
        self.entry_levels_key = None
        self.current_snapshot: TerminalSnapshot | None = None
        self.current_preview: TradePreview | None = None
        self.traces: dict[str, MetricView] = {}
        self.last_performance_update = 0.0
        self.last_snapshot_ms = 0
        self.last_inspector_update = 0.0
        self.docks: dict[str, QDockWidget] = {}

        self.charts = TerminalCharts()
        self.charts.setMinimumSize(360, 260)
        self.setCentralWidget(self.charts)
        self.overview = OverviewPanel()
        self.overview.market_minutes.setCurrentIndex(self.overview.market_minutes.findData(minutes))
        self.orderbook = OrderBookPanel()
        self.buy_percent = BuyPercentChart()
        self.trading = TradingPanel()
        if self.live_gateway.available or self.us_gateway.available:
            self.trading.enable_live()
        self.performance = PerformancePanel()
        self.replay = ReplayPanel(self.service.database)
        self.inspector = CalculationInspector()

        self._add_dock("Market Overview", self.overview, Qt.DockWidgetArea.LeftDockWidgetArea, "overview")
        self._add_dock("Order Book", self.orderbook, Qt.DockWidgetArea.BottomDockWidgetArea, "orderbook")
        self._add_dock("UP vs DOWN · Live buy %", self.buy_percent, Qt.DockWidgetArea.BottomDockWidgetArea, "buypercent")
        self._add_dock("Manual Trading", self.trading, Qt.DockWidgetArea.RightDockWidgetArea, "trading")
        self._add_dock("Calculation Inspector", self.inspector, Qt.DockWidgetArea.BottomDockWidgetArea, "inspector")
        self._add_dock("Performance", self.performance, Qt.DockWidgetArea.BottomDockWidgetArea, "performance")
        self._add_dock("Historical Replay", self.replay, Qt.DockWidgetArea.BottomDockWidgetArea, "replay")
        self._connect_signals()
        self._build_menu()
        self._apply_style()
        self._default_workspace()
        self._restore_workspace()
        self.position_border = PositionBorder(self)

        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self._refresh)
        self.timer.start(16)
        self.service.start()
        self.account_service.start()
        QTimer.singleShot(2_000, self._load_initial_history)

    def _add_dock(self, title, widget, area, name: str) -> QDockWidget:
        dock = QDockWidget(title, self)
        dock.setObjectName(name)
        dock.setMinimumSize(180, 100)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        scroll.setWidget(widget)
        dock.setWidget(scroll)
        self.addDockWidget(area, dock)
        self.docks[name] = dock
        return dock

    def _connect_signals(self) -> None:
        self.overview.metric_selected.connect(self._select_metric)
        self.overview.threshold_submitted.connect(self._change_threshold)
        self.overview.auto_threshold_requested.connect(self._change_threshold)
        self.overview.window_changed.connect(self.service.set_window)
        self.overview.market_minutes_changed.connect(self._change_market)
        self.orderbook.metric_selected.connect(self._select_metric)
        self.trading.preview_requested.connect(self._preview_trade)
        self.trading.submit_requested.connect(self._submit_trade)
        self.trading.emergency_requested.connect(self._emergency_stop)
        self.trading.quick_requested.connect(self._quick_trade)
        self.trading.execution_mode.currentTextChanged.connect(self._trading_mode_changed)
        self.quick_updated.connect(self._quick_result)
        self.performance.range_requested.connect(self._request_performance)
        self.performance.refresh_requested.connect(lambda: self._request_performance(force=True))
        self.performance.expand_requested.connect(lambda: self.resizeDocks(
            [self.docks["performance"]], [max(360, self.height() // 2)], Qt.Orientation.Vertical,
        ))
        self.history_updated.connect(self._history_result)

    def _build_menu(self) -> None:
        workspace = self.menuBar().addMenu("Workspace")
        save = QAction("Save layout", self)
        save.setShortcut(QKeySequence.StandardKey.Save)
        save.triggered.connect(self._save_workspace)
        reset = QAction("Reset layout", self)
        reset.triggered.connect(self._reset_workspace)
        workspace.addActions([save, reset])
        self.lock_panels = QAction("Lock panel positions", self, checkable=True)
        self.lock_panels.setChecked(True)
        self.lock_panels.toggled.connect(self._set_panels_locked)
        workspace.addAction(self.lock_panels)
        self.focus_chart = QAction("Focus chart", self, checkable=True)
        self.focus_chart.setShortcut(QKeySequence("F11"))
        self.focus_chart.toggled.connect(self._focus_chart)
        workspace.addAction(self.focus_chart)
        panels = self.menuBar().addMenu("Panels")
        for dock in self.docks.values():
            panels.addAction(dock.toggleViewAction())
        self._set_panels_locked(True)
        QShortcut(QKeySequence("Ctrl+P"), self, self.trading.preview_button.click)
        QShortcut(QKeySequence("Escape"), self, self._emergency_stop)

    def _focus_chart(self, focused: bool) -> None:
        if focused:
            self.visible_panels = [name for name, dock in self.docks.items() if dock.isVisible()]
            for dock in self.docks.values():
                dock.hide()
        else:
            for name in getattr(self, "visible_panels", ("overview", "trading", "orderbook")):
                self.docks[name].show()

    def _change_market(self, minutes: int) -> None:
        self.trading.reset_quick_arming()
        self.current_preview = None
        self.trading.clear_preview("Market changed. Preview an order for the selected market.")
        self.service.set_market_minutes(minutes)

    def _change_threshold(self, value: float | None = None) -> None:
        if value is None:
            self.service.reset_auto_threshold()
        else:
            self.service.set_manual_threshold(value)
        self.current_preview = None
        self.trading.clear_preview("Price to beat updated. Preview again using the new estimate.")

    def _set_panels_locked(self, locked: bool) -> None:
        features = QDockWidget.DockWidgetFeature.DockWidgetClosable
        if not locked:
            features |= (
                QDockWidget.DockWidgetFeature.DockWidgetMovable
                | QDockWidget.DockWidgetFeature.DockWidgetFloatable
            )
        for dock in self.docks.values():
            dock.setFeatures(features)

    def _default_workspace(self) -> None:
        for dock in self.docks.values():
            dock.setFloating(False)
            self.removeDockWidget(dock)
        for name, area in (
            ("overview", Qt.DockWidgetArea.LeftDockWidgetArea),
            ("trading", Qt.DockWidgetArea.RightDockWidgetArea),
            ("orderbook", Qt.DockWidgetArea.BottomDockWidgetArea),
            ("buypercent", Qt.DockWidgetArea.BottomDockWidgetArea),
            ("inspector", Qt.DockWidgetArea.BottomDockWidgetArea),
            ("performance", Qt.DockWidgetArea.BottomDockWidgetArea),
            ("replay", Qt.DockWidgetArea.BottomDockWidgetArea),
        ):
            self.addDockWidget(area, self.docks[name])
            self.docks[name].show()
        for name in ("orderbook", "inspector", "replay"):
            self.docks[name].hide()
        self.tabifyDockWidget(self.docks["buypercent"], self.docks["performance"])
        self.docks["buypercent"].raise_()
        self.resizeDocks([self.docks["overview"], self.docks["trading"]], [250, 330], Qt.Orientation.Horizontal)
        self.resizeDocks([self.docks["buypercent"]], [230], Qt.Orientation.Vertical)

    def _apply_style(self) -> None:
        self.setStyleSheet(
            """
            QMainWindow, QWidget { background: #0c1117; color: #d8dee6; }
            QDockWidget { font-weight: 600; }
            QDockWidget::title { background: #151c24; padding: 7px; }
            QPushButton { background: #151c24; border: 1px solid #2a3542; border-radius: 4px;
                          padding: 7px; text-align: left; }
            QPushButton:hover { border-color: #43a6ff; background: #192431; }
            QPushButton[warning="true"] { border-color: #e36a6a; }
            QPushButton#emergency { color: #ff8787; border-color: #e36a6a; font-weight: 700; }
            QPlainTextEdit, QLineEdit, QComboBox, QDoubleSpinBox, QTableWidget, QListWidget {
                background: #10171f; border: 1px solid #2a3542; color: #d8dee6;
                selection-background-color: #24557a;
            }
            QPlainTextEdit { font-family: Menlo, monospace; font-size: 12px; }
            QLabel#status { color: #f4b942; background: #151c24; padding: 10px; }
            QHeaderView::section { background: #151c24; color: #b8c2cc; padding: 4px; }
            QTabBar::tab { background: #151c24; padding: 8px 18px; }
            QTabBar::tab:selected { background: #24557a; }
            QPushButton[direction="positive"] { color: #55d187; }
            QPushButton[direction="negative"] { color: #ff6b78; }
            QMainWindow::separator { background: #223140; width: 5px; height: 5px; }
            QMainWindow::separator:hover { background: #43a6ff; }
            QScrollArea { border: none; }
            """
        )

    def _refresh(self) -> None:
        snapshot = self.service.snapshot()
        if snapshot.now_ms == self.last_snapshot_ms:
            return
        self.last_snapshot_ms = snapshot.now_ms
        self.current_snapshot = snapshot
        if self.current_preview and (
            snapshot.market is None or self.current_preview.market_id != snapshot.market.market_id
        ):
            self.current_preview = None
            self.trading.clear_preview("Market changed. Preview an order for the current market.")
        metrics = {metric.name: metric for metric in snapshot.metrics}
        metrics.update(self._context_metrics(snapshot))
        self.traces = metrics
        if self.docks["inspector"].isVisible() and time.monotonic() - self.last_inspector_update >= 0.25:
            self.inspector.set_metrics(metrics)
            self.last_inspector_update = time.monotonic()
        self.overview.update_snapshot(snapshot, {
            name: self._format(metrics.get(name)) for name in self.overview.NAMES
        })
        self.orderbook.update_books(snapshot.up_book, snapshot.down_book)
        self.orderbook.update_trades(snapshot.recent_trades)
        self.charts.update_snapshot(snapshot, metrics)
        self.buy_percent.update_snapshot(snapshot)
        account = self.account_service.snapshot()
        if self.mode == "demo":
            account = replace(account, cash_balance=self.broker.cash_balance)
        self.trading.update_account(account)
        self._update_quick_state(snapshot, account)
        self._update_position_exit(snapshot, account)
        self._update_position_alert(account)
        self._update_trade_entries(snapshot, account)
        model_probability = (
            snapshot.ml_probability
            if snapshot.ml_probability is not None else snapshot.analytic_probability
        )
        self.trading.set_model_probability(model_probability)
        selected = self.trading.outcome.currentText()
        book = snapshot.up_book if selected == "Up" else snapshot.down_book
        full_book = self.service.order_book(selected).snapshot(10_000)
        live_price = (
            book.best_ask if self.trading.side.currentText() == "BUY" else book.best_bid
        )
        self.trading.set_market_price(live_price if math.isfinite(live_price) else None)
        scenario_budget = self.trading.scenario_budget()
        if snapshot.market and full_book.asks and scenario_budget > 0:
            probability = (
                model_probability if selected == "Up"
                else (1.0 - model_probability if model_probability is not None else None)
            )
            try:
                scenario = core.analyze_budget(
                    scenario_budget,
                    probability if probability is not None else math.nan,
                    list(full_book.asks),
                    snapshot.market.fee_rate or 0.0,
                )
                self.trading.show_budget_scenario(
                    scenario, probability is not None,
                    ("paper cash" if self.mode == "demo" else
                     "US buying power" if account.buying_power is not None else
                     "available cash" if account.cash_balance is not None else "manual amount"),
                )
            except Exception as exc:
                self.trading.clear_budget_scenario(f"All-in return scenario unavailable: {exc}")
        else:
            self.trading.clear_budget_scenario("Waiting for live buy quotes…")
        if time.monotonic() - self.last_performance_update >= 1.0:
            marks = {}
            if snapshot.market:
                if math.isfinite(snapshot.up_book.midpoint):
                    marks[(snapshot.market.market_id, "Up")] = snapshot.up_book.midpoint
                if math.isfinite(snapshot.down_book.midpoint):
                    marks[(snapshot.market.market_id, "Down")] = snapshot.down_book.midpoint
            if self.mode != "live" or self.service.venue != "us":
                self.performance.update_performance(self.broker.performance(marks))
            elif (not self.docks["performance"].visibleRegion().isEmpty()
                  and getattr(self.account_service, "us_client", None) is not None
                  and self.history_thread is None and time.monotonic() - self.last_history_request >= 30):
                self._request_performance()
            self.last_performance_update = time.monotonic()
        title = snapshot.market.title if snapshot.market else "No active market"
        render_age = max(0, round(time.time() * 1000) - snapshot.now_ms)
        self.statusBar().showMessage(
            f"{title} | {snapshot.price_source} | "
            f"price feed {self._latency(snapshot.price_latency_ms)} | "
            f"book feed {self._latency(snapshot.book_latency_ms)} | "
            f"calculate {snapshot.calculation_latency_ms}ms | render age {render_age}ms"
            + (" | LIVE POSITION: " + "/".join(sorted(self.position_border.active_sides)).upper()
               if self.position_border.active_sides else "")
        )

    def _update_position_alert(self, account) -> None:
        sides = set()
        if self.mode == "live" and self.service.venue == "us":
            sides = {"Up" if quantity > 0 else "Down" for slug, quantity in account.positions.items()
                     if slug.startswith("cpc-btc-updown-") and abs(quantity) > 1e-8}
        self.position_border.set_sides(sides)

    def _update_position_exit(self, snapshot: TerminalSnapshot, account) -> None:
        market = snapshot.market
        result = {"status": "unavailable", "reason": "Waiting for the active market."}
        if market is None:
            self.trading.show_position_exit(result)
            return
        if not market.start_ms <= round(time.time() * 1000) < market.end_ms:
            result["reason"] = "This market is not open for trading."
            self.trading.show_position_exit(result)
            return
        paper = self.trading.execution_mode.currentText() != "LIVE"
        if paper:
            quantities = self.broker.positions(market.market_id)
            held = [(outcome, quantity) for outcome, quantity in quantities.items() if quantity > 1e-8]
            costs = self.broker.position_costs(market.market_id)
            entry_prices = self.broker.position_entry_prices(market.market_id)
        else:
            now = round(time.time() * 1000)
            if (account.positions_status != "Live" or now - max(
                    account.positions_updated_ms, account.stream_updated_ms) > 30_000):
                result["reason"] = "Waiting for current live position data."
                self.trading.show_position_exit(result)
                return
            signed = account.positions.get(market.slug, 0.0)
            held = [("Up" if signed > 0 else "Down", abs(signed))] if abs(signed) > 1e-8 else []
            outcome = held[0][0] if held else ""
            costs = {outcome: account.position_costs.get(market.slug)}
            entry_prices = {outcome: account.position_entry_prices.get(market.slug)}
        if not held:
            self.trading.show_position_exit({"status": "flat", "paper": paper})
            return
        if len(held) > 1:
            result["reason"] = "Multiple paper positions are open; close one side to view this estimate."
            self.trading.show_position_exit(result)
            return
        outcome, quantity = held[0]
        cost = costs.get(outcome)
        entry = entry_prices.get(outcome)
        result.update(outcome=outcome, quantity=quantity, cost_basis=cost, entry_price=entry, paper=paper)
        if not paper and (self.quick_busy or market.slug in account.pending):
            result["reason"] = "An order is pending; waiting for the confirmed position."
        elif cost is None:
            result["reason"] = "Remaining entry cost is not available yet."
        elif snapshot.book_stale:
            result["reason"] = "Waiting for fresh executable bids."
        elif market.fee_rate is None:
            result["reason"] = "The sell fee schedule is not available."
        else:
            with self.service.lock:
                if self.service.market is None or self.service.market.market_id != market.market_id:
                    result["reason"] = "Market changed; waiting for its position and bids."
                    self.trading.show_position_exit(result)
                    return
                bids = [level for level in self.service.order_book(outcome).snapshot(10_000).bids
                        if 0 < level.price < 1]
            try:
                estimate = core.analyze_exit(quantity, cost, bids, market.fee_rate, market.venue == "us")
                if estimate.filled_shares > 1e-8:
                    result = {
                        "status": "position", "outcome": outcome, "quantity": quantity,
                        "cost_basis": cost, "estimate": estimate, "paper": paper,
                        "entry_price": entry,
                        "reason": "Live bid-depth estimate after sell fees; entry fees are already in cost. "
                                  "Final fills and per-fill fee rounding can differ.",
                    }
                else:
                    result["reason"] = "There are no executable bids for your position."
            except ValueError:
                result["reason"] = "Position cost or live bid data is unavailable."
        self.trading.show_position_exit(result)

    def _update_trade_entries(self, snapshot: TerminalSnapshot, account) -> None:
        market = snapshot.market
        if market is None:
            self.buy_percent.set_entry_levels([], market_id="")
            self.trading.show_last_buy(None)
            self.entry_levels_key = None
            return
        fills = account.entry_fills
        live_key = (getattr(self.history_service, "revision", 0), len(fills),
                    fills[-1].get("id") if fills else None)
        if live_key != self.trade_events_key:
            get_events = getattr(self.history_service, "events_snapshot", lambda: ())
            self.trade_events = (*get_events(), *fills)
            self.trade_events_key = live_key
        paper = self.trading.execution_mode.currentText() != "LIVE"
        paper_events = ()
        quantities = {}
        if paper:
            paper_events = tuple({
                "id": f"paper:{row['id']}", "market": row["market_id"],
                "timestamp_ms": row["timestamp_ms"], "side": row["side"],
                "outcome": row["outcome"], "quantity": row["quantity"], "price": row["price"],
            } for row in self.service.database.paper_trades())
            quantities = self.broker.positions(market.market_id)
        ticket_events = paper_events if paper else self.trade_events
        ticket_market = market.market_id if paper else market.slug
        buys = [row for row in ticket_events if row.get("side") == "BUY"
                and row.get("price") is not None and row.get("outcome") in ("Up", "Down")]
        current_buys = [row for row in buys if row.get("market") == ticket_market]
        latest = max(current_buys or buys, key=lambda row: row.get("timestamp_ms", 0), default=None)
        if latest is not None:
            latest = dict(latest, paper=paper, previous_market=latest.get("market") != ticket_market,
                          time=datetime.fromtimestamp(latest["timestamp_ms"] / 1000).astimezone().isoformat())
        self.trading.show_last_buy(latest)

        signed = account.positions.get(market.slug, 0.0) if self.mode == "live" and self.service.venue == "us" else 0.0
        live = abs(signed) > 1e-8 or not paper
        if live:
            events, slug = self.trade_events, market.slug
            average = account.position_entry_prices.get(slug)
            event_key = live_key
        else:
            side = next((side for side, quantity in quantities.items() if quantity > 1e-8), None)
            signed = quantities.get(side, 0) * (-1 if side == "Down" else 1)
            events, slug = paper_events, market.market_id
            average = self.broker.position_entry_prices(slug).get(side) if side else None
            event_key = (len(events), events[-1]["id"] if events else None)
        key = (market.market_id, live, signed, average, event_key)
        if key != self.entry_levels_key:
            levels = entry_levels(events, slug, signed, average)
            if not live:
                levels = [dict(level, label="Paper bought") for level in levels]
            self.buy_percent.set_entry_levels(levels, market_id=market.market_id)
            self.entry_levels_key = key

    def _load_initial_history(self) -> None:
        if not self.history_service.stop_event.is_set() and getattr(self.account_service, "us_client", None) is not None:
            self._request_performance()

    def _request_performance(self, start_ms=None, end_ms=None, force: bool = False) -> None:
        if self.history_service.stop_event.is_set():
            return
        if self.mode != "live" or self.service.venue != "us":
            self.performance.set_error("Live US account history is available in live US data mode.")
            return
        if start_ms is None:
            start_ms, end_ms = self.performance.current_range()
        self.history_serial += 1
        self.history_pending = (int(start_ms), int(end_ms), force, self.history_serial)
        self.performance.set_loading(True)
        self.last_history_request = time.monotonic()
        if self.history_thread is None:
            self._start_history_request()

    def _start_history_request(self) -> None:
        start, end, force, serial = self.history_pending
        self.history_pending = None

        def load():
            try:
                report = self.history_service.fetch(
                    start, end, force=force,
                    progress=lambda message: self.history_updated.emit((serial, "progress", message)),
                    cancelled=lambda: serial != self.history_serial,
                )
                self.history_updated.emit((serial, "report", report))
            except Exception as exc:
                self.history_updated.emit((serial, "error", str(exc)))

        self.history_thread = threading.Thread(target=load, name="us-performance", daemon=True)
        self.history_thread.start()

    def _history_result(self, update) -> None:
        if self.history_service.stop_event.is_set():
            return
        serial, kind, value = update
        if kind == "progress":
            if serial == self.history_serial:
                self.performance.set_loading(True, value)
            return
        self.history_thread = None
        if self.history_pending is not None:
            self._start_history_request()
        elif serial == self.history_serial:
            if kind == "report":
                self.performance.update_us_performance(value)
            else:
                self.performance.set_error(value)

    def _trading_mode_changed(self, mode: str) -> None:
        self.current_preview = None
        self.quick_message = ""
        self.trading.clear_preview("")
        venue = "Polymarket US" if self.service.venue == "us" else "Polymarket"
        self.setWindowTitle(f"{venue} BTC Terminal — {self.mode.upper()} / {mode}")
        if self.current_snapshot:
            self._update_quick_state(self.current_snapshot, self.account_service.snapshot())
            self._update_position_exit(self.current_snapshot, self.account_service.snapshot())

    def _update_quick_state(self, snapshot: TerminalSnapshot, account) -> None:
        market = snapshot.market
        market_id = market.market_id if market else ""
        if market_id != self.quick_market_id:
            self.quick_market_id = market_id
            self.trading.reset_quick_arming()
            if not self.quick_busy:
                self.quick_message = ""
        ready = bool(market and market.start_ms <= snapshot.now_ms < market.end_ms
                     and not snapshot.book_stale and not self.broker.emergency_stopped)
        reason = self.quick_message
        blocked: set[str] = set()
        quantities: dict[str, float] = {}
        if self.trading.execution_mode.currentText() == "LIVE":
            now = round(time.time() * 1000)
            account_ready = account.trading_ready(now)
            ready = ready and self.us_gateway.available and account_ready and market.venue == "us"
            signed = account.positions.get(market.slug, 0.0) if market else 0.0
            quantities = {"Up": max(0.0, signed), "Down": max(0.0, -signed)}
            if market and market.slug in account.pending:
                blocked = {"Up", "Down"}
                reason = reason or "Open order on this market · waiting for execution"
            cash = account.buying_power
            if not account_ready:
                reason = "Waiting for live positions and open orders"
            elif not self.us_gateway.available:
                reason = self.us_gateway.reason
            elif account.error:
                reason = reason or "Using recent account data · reconnecting"
        else:
            quantities = self.broker.positions(market_id) if market else {}
            cash = self.broker.cash_balance
            reason = reason or f"Paper cash ${cash:,.2f} · one click records a paper trade"
        if self.broker.emergency_stopped:
            reason = "Trading stopped · restart the terminal to resume"
        elif not market:
            reason = "Waiting for the active market"
        elif snapshot.book_stale:
            reason = "Waiting for current executable quotes"
        self.trading.update_quick_state(
            {side for side, quantity in quantities.items() if quantity > 1e-8},
            quantities, blocked, ready, self.quick_busy, reason, cash,
        )
        if self.quick_busy and self.quick_message:
            self.trading.quick_status.setText(self.quick_message)

    def _quick_trade(self, action: str, outcome: str, budget: float) -> None:
        snapshot = self.current_snapshot
        if self.quick_busy or self.broker.emergency_stopped:
            return
        try:
            if (snapshot is None or snapshot.market is None or snapshot.book_stale
                    or not snapshot.market.start_ms <= round(time.time() * 1000) < snapshot.market.end_ms):
                raise ValueError("Wait for the active market and current executable quotes.")
            market = snapshot.market
            if self.service.market != market:
                raise ValueError("Market changed; wait for the new quotes.")
            self.current_preview = None
            if self.trading.execution_mode.currentText() == "PAPER":
                trade_id = self.broker.quick_trade(
                    market, outcome, action, budget, self.service.order_book(outcome),
                )
                self.quick_message = f"Paper {action} {outcome.upper()} recorded · #{trade_id}"
                self._update_quick_state(snapshot, self.account_service.snapshot())
                return
            if not self.trading.quick_live_armed.isChecked():
                raise ValueError("Arm live quick orders first.")
            with self.service.lock:
                if self.service.market != market:
                    raise ValueError("Market changed; wait for the new quotes.")
                book = self.service.order_book(outcome).snapshot()
            if not book.timestamp_ms or round(time.time() * 1000) - book.timestamp_ms > 10_000:
                raise ValueError("Wait for current executable quotes.")
            quote = book.best_ask if action == "BUY" else book.best_bid
            if not math.isfinite(quote) or not 0 < quote < 1:
                raise ValueError("No executable quote for this side.")
            request = {"market": market, "outcome": outcome, "action": action,
                       "budget": budget, "quote": quote,
                       "slippage_ticks": self.trading.quick_slippage.value()}
            self.quick_busy = True
            self.quick_message = f"Sending LIVE {action} {outcome.upper()}…"
            self._update_quick_state(snapshot, self.account_service.snapshot())
            self.quick_thread = threading.Thread(
                target=self._run_quick_order, args=(request,), name="quick-order", daemon=True,
            )
            self.quick_thread.start()
        except Exception as exc:
            self.quick_message = str(exc)
            if snapshot:
                self._update_quick_state(snapshot, self.account_service.snapshot())

    def _run_quick_order(self, request: dict) -> None:
        try:
            slug = request["market"].slug
            if request["action"] == "BUY":
                result = self.us_gateway.buy(
                    slug, request["outcome"], request["budget"], armed=True,
                    current_price=request["quote"],
                    slippage_ticks=request["slippage_ticks"],
                )
            else:
                result = self.us_gateway.sell_all(
                    slug, request["outcome"], armed=True, current_price=request["quote"],
                    slippage_ticks=request["slippage_ticks"],
                )
            self.quick_updated.emit((request, result, result.status == "rejected", ""))
            if result.status == "rejected":
                return
            while not self.quick_stop.wait(0.05):
                try:
                    pending = self.us_gateway.reconcile(slug)
                except ValueError:
                    continue
                if pending is None:
                    self.quick_updated.emit((request, result, True, ""))
                    return
                if pending != result:
                    result = pending
                    self.quick_updated.emit((request, result, result.status == "rejected", ""))
                    if result.status == "rejected":
                        return
        except Exception as exc:
            self.quick_updated.emit((request, None, True, str(exc)))

    def _quick_result(self, update: tuple) -> None:
        request, result, done, error = update
        self.quick_busy = not done
        self.quick_message = error or (
            f"LIVE {request['action']} {request['outcome'].upper()}: {result.message}"
            + (" · syncing position…" if not done and result.status in ("filled", "partial") else "")
        )
        if result and not request.get("journaled"):
            request["journaled"] = self.service.database.record_live_order(
                request["market"].market_id, request["outcome"], request["action"],
                result.filled_quantity, request["quote"], result.order_id, result.status, result.raw,
            )
        elif result:
            self.service.database.update_live_order(
                request["journaled"], result.filled_quantity, result.status, result.raw,
            )
        if self.current_snapshot:
            self._update_quick_state(self.current_snapshot, self.account_service.snapshot())

    @staticmethod
    def _context_metrics(snapshot: TerminalSnapshot) -> dict[str, MetricView]:
        result: dict[str, MetricView] = {}
        now = snapshot.now_ms
        if snapshot.price is not None:
            result["BTC Price"] = MetricView(
                "BTC Price", snapshot.price, "USD", "latest selected reference observation",
                (("price", snapshot.price),), "latest observation", now, now,
                snapshot.price_source, "", snapshot.price_quality,
            )
        if snapshot.threshold is not None:
            result["Settlement Threshold"] = MetricView(
                "Settlement Threshold", snapshot.threshold, "USD", "opening settlement-feed observation",
                (("threshold", snapshot.threshold),), "market opening", now, now,
                snapshot.threshold_source, "must match the market's exact resolution rule",
                "manual override" if "manual" in snapshot.threshold_source.lower() else "observed",
            )
        if snapshot.price is not None and snapshot.threshold is not None:
            distance = snapshot.price - snapshot.threshold
            result["Distance to Threshold"] = MetricView(
                "Distance to Threshold", distance, "USD", "current_reference_price - settlement_threshold",
                (("current_reference_price", snapshot.price), ("settlement_threshold", snapshot.threshold)),
                "current", now, now, snapshot.price_source, "", snapshot.price_quality,
            )
        result["Time Remaining"] = MetricView(
            "Time Remaining", snapshot.seconds_remaining, "seconds", "max(0, market_end - now)",
            (("market_end_ms", float(snapshot.market.end_ms if snapshot.market else 0)),
             ("now_ms", float(now))), "current", now, now, "local clock + market metadata",
            "system clock is synchronized", "observed",
        )
        for name, value, source in (
            ("Price Feed Latency", snapshot.price_latency_ms, snapshot.price_source),
            ("Book Feed Latency", snapshot.book_latency_ms, "Polymarket CLOB websocket"),
            ("Calculation Latency", snapshot.calculation_latency_ms, "local C++ engine"),
        ):
            if value is not None:
                result[name] = MetricView(
                    name, float(value), "ms", "local_receive_timestamp - source_timestamp",
                    (("latency_ms", float(value)),), "latest event", now, now, source,
                    "source and local clocks may differ", "observed",
                )
        return result

    @staticmethod
    def _format(metric: MetricView | None) -> str:
        if metric is None or not math.isfinite(metric.value):
            return "unavailable"
        if metric.units == "USD":
            return f"${metric.value:,.2f}"
        if metric.units.startswith("USDC"):
            return f"{metric.value:.4f}"
        if metric.units.startswith("%") or metric.units == "%":
            return f"{metric.value:.2f}%"
        if metric.units == "seconds":
            return f"{metric.value:.1f}s"
        if metric.units == "ms":
            return f"{metric.value:.0f}ms"
        return f"{metric.value:,.5f} {metric.units}"

    @staticmethod
    def _latency(value: int | None) -> str:
        return "unavailable" if value is None else f"{value}ms"

    def _select_metric(self, name: str) -> None:
        self.docks["inspector"].show()
        self.docks["inspector"].raise_()
        self.inspector.set_metrics(self.traces)
        self.inspector.select(name)

    def _preview_trade(self, request: dict) -> None:
        snapshot = self.current_snapshot
        if not snapshot or not snapshot.market:
            self.trading.clear_preview("An active market is required.")
            return
        try:
            probability_up = (
                (snapshot.ml_probability
                 if snapshot.ml_probability is not None else snapshot.analytic_probability)
                if request["use_model_probability"] else request["probability_up"]
            )
            if probability_up is None:
                raise ValueError("Model probability unavailable; enter a probability or set the threshold.")
            self.broker.bankroll = request["bankroll"]
            preview = self.broker.preview(
                snapshot.market,
                request["outcome"],
                request["side"],
                request["quantity"],
                request["limit_price"],
                probability_up,
                self.service.order_book(request["outcome"]),
                request["slippage"],
                request["kelly"],
                request["max_exposure"],
                request["safety_margin"],
            )
            self.current_preview = preview
            self.current_execution_mode = request["execution_mode"]
            self.trading.show_preview(preview)
            if request["execution_mode"] == "LIVE" and snapshot.market.venue == "us":
                self.trading.submit_button.setEnabled(False)
                self.trading.submit_button.setText("Use amount or quick buttons for live US orders")
            self._add_trade_metrics(preview)
        except Exception as exc:
            self.current_preview = None
            self.trading.clear_preview(str(exc))

    def _add_trade_metrics(self, preview: TradePreview) -> None:
        analytics = preview.analytics
        now = round(time.time() * 1000)
        values = (
            ("Trade Net EV", analytics.net_ev_per_share, "USDC/share", "probability - price - fee - slippage"),
            ("Trade Break-Even Probability", analytics.break_even_probability, "probability", "price + fee + slippage"),
            ("Trade Expected ROI", analytics.expected_roi, "ratio", "net_EV / maximum_loss_per_share"),
            ("Trade Full Kelly", analytics.full_kelly, "bankroll fraction", "cost-adjusted binary Kelly fraction"),
            ("Trade Suggested Quantity", analytics.suggested_quantity, "shares", "min(Kelly capital, max exposure) / cost"),
        )
        for name, value, units, formula in values:
            self.traces[name] = MetricView(
                name, value, units, formula,
                (("probability", analytics.probability), ("price", analytics.price),
                 ("fee_per_share", analytics.fee_per_share),
                 ("slippage_per_share", analytics.slippage_per_share)),
                "order preview", now, now, "C++ risk engine + live CLOB depth",
                "one binary share pays 1 or 0 USDC", "paper preview",
            )
        self.inspector.set_metrics(self.traces)
        self._select_metric("Trade Net EV")

    def _submit_trade(self) -> None:
        if not self.current_preview:
            return
        if getattr(self, "current_execution_mode", "PAPER") == "LIVE":
            self._submit_live_trade()
            return
        answer = QMessageBox.question(
            self,
            "Confirm paper order",
            f"Submit PAPER {self.current_preview.side} {self.current_preview.quantity:.2f} "
            f"{self.current_preview.outcome} @ {self.current_preview.execution_price:.4f}?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            trade_id = self.broker.submit(self.current_preview, confirmed=True)
            self.trading.clear_preview(f"Paper trade #{trade_id} recorded.")
            self.current_preview = None
        except Exception as exc:
            self.trading.clear_preview(str(exc))

    def _submit_live_trade(self) -> None:
        preview = self.current_preview
        snapshot = self.current_snapshot
        if not preview or not snapshot or not snapshot.market:
            return
        phrase, accepted = QInputDialog.getText(
            self, "Confirm LIVE order",
            f"Type SUBMIT LIVE to place a real {preview.side} order for "
            f"{preview.quantity:.2f} {preview.outcome} shares:",
            QLineEdit.EchoMode.Normal,
        )
        if not accepted:
            return
        try:
            response = self.live_gateway.submit_limit(
                snapshot.market, preview.outcome, preview.side,
                preview.limit_price, preview.quantity, phrase,
            )
            ok = bool(getattr(response, "ok", False))
            order_id = str(getattr(response, "order_id", ""))
            status = str(getattr(response, "status", "rejected"))
            response_data = {
                "ok": ok,
                "order_id": order_id,
                "status": status,
                "code": str(getattr(response, "code", "")),
                "message": str(getattr(response, "message", "")),
            }
            self.service.database.record_live_order(
                snapshot.market.market_id, preview.outcome, preview.side,
                preview.quantity, preview.limit_price, order_id, status, response_data,
            )
            if not ok:
                raise RuntimeError(response_data["message"] or response_data["code"] or "order rejected")
            self.trading.clear_preview(f"LIVE order accepted: {order_id} ({status}).")
            self.current_preview = None
            self.account_service.refresh()
        except Exception as exc:
            self.trading.clear_preview(f"LIVE order failed: {exc}")

    def _emergency_stop(self) -> None:
        self.broker.emergency_stop()
        self.trading.reset_quick_arming()
        self.current_preview = None
        message = "EMERGENCY STOP active. Restart the application to resume trading."
        if self.live_gateway.available:
            try:
                result = self.live_gateway.cancel_all()
                canceled = len(getattr(result, "canceled", ()))
                not_canceled = len(getattr(result, "not_canceled", {}))
                message += f" Live cancel-all returned {canceled} canceled, {not_canceled} not canceled."
            except Exception as exc:
                message += f" LIVE CANCEL-ALL FAILED: {exc}"
        self.trading.clear_preview(message)
        self.quick_message = "Trading stopped · live quick orders disarmed"
        if self.current_snapshot:
            self._update_quick_state(self.current_snapshot, self.account_service.snapshot())

    def _save_workspace(self) -> None:
        settings = QSettings("btc-quant-terminal", "workspace")
        settings.setValue("geometry", self.saveGeometry())
        settings.setValue("state", self.saveState(self.LAYOUT_VERSION))
        settings.setValue("layout_version", self.LAYOUT_VERSION)
        settings.setValue("panels_locked", self.lock_panels.isChecked())
        settings.setValue("charts", self.charts.workspace_state())
        settings.setValue("market_minutes", self.service.market_minutes)

    def _restore_workspace(self) -> None:
        settings = QSettings("btc-quant-terminal", "workspace")
        geometry = settings.value("geometry")
        if isinstance(geometry, QByteArray):
            self.restoreGeometry(geometry)
        if settings.value("layout_version", 0, type=int) != self.LAYOUT_VERSION:
            return
        state = settings.value("state")
        if isinstance(state, QByteArray):
            self.restoreState(state, self.LAYOUT_VERSION)
        self.lock_panels.setChecked(settings.value("panels_locked", True, type=bool))
        self.charts.restore_workspace(settings.value("charts", {}))
        minutes = settings.value("market_minutes", self.service.market_minutes, type=int)
        if minutes in (5, 15):
            self.overview.market_minutes.setCurrentIndex(self.overview.market_minutes.findData(minutes))

    def _reset_workspace(self) -> None:
        settings = QSettings("btc-quant-terminal", "workspace")
        settings.clear()
        self.focus_chart.setChecked(False)
        self._default_workspace()
        self.charts.restore_workspace({"layout": "Side by side"})
        self.lock_panels.setChecked(True)
        self.statusBar().showMessage("Default layout restored. Drag a divider to resize panels.", 4000)

    def closeEvent(self, event) -> None:  # noqa: N802
        self.timer.stop()
        self.position_border.timer.stop()
        self.quick_stop.set()
        self.history_service.stop_event.set()
        if self.history_thread:
            self.history_thread.join(timeout=7)
        if self.quick_thread:
            self.quick_thread.join(timeout=5)
        self.us_gateway.close()
        self._save_workspace()
        self.account_service.stop()
        self.service.stop()
        super().closeEvent(event)
