import time

import btc_quant_core as core
import pytest

from market_data.models import MarketInfo, PriceTick
from replay import ReplaySession
from storage import Database
from trading import AccountService, LiveOrderGateway, PaperBroker


def market_fixture() -> MarketInfo:
    now = round(time.time() * 1000)
    return MarketInfo(
        "event", "market", "slug", "Demo market", "condition", ("Up", "Down"),
        ("up", "down"), now, now + 300_000, "source", "rules", 0.07, 1000, 500, False,
    )


def test_record_replay_and_paper_trade(tmp_path) -> None:
    database = Database(tmp_path / "terminal.db")
    market = market_fixture()
    database.record_market(market)
    database.record_price(market.market_id, PriceTick(100, 1_000, 1_001, "fixture"))
    database.record_price(market.market_id, PriceTick(101, 2_000, 2_001, "fixture"))
    book = core.OrderBook()
    book.set_snapshot([core.Level(0.49, 20)], [core.Level(0.51, 20)], 1_000)
    database.record_book(market.market_id, "Up", book.snapshot())

    replay = ReplaySession(database, market.market_id)
    assert replay.index == 0
    assert not replay.poll()
    assert len(replay.rows) == 3

    broker = PaperBroker(database)
    preview = broker.preview(market, "Up", "BUY", 10, 0.52, 0.60, book, 0, 0.25, 100)
    assert preview.complete
    trade_id = broker.submit(preview, confirmed=True)
    assert trade_id > 0
    with pytest.raises(ValueError):
        broker.submit(preview, confirmed=False)
    database.settle_market(market.market_id, "Up")
    assert database.paper_trades()[0]["pnl"] > 0
    database.close()


def test_live_gateway_is_opt_in(monkeypatch) -> None:
    monkeypatch.delenv("POLYMARKET_LIVE_ENABLED", raising=False)
    gateway = LiveOrderGateway()
    assert not gateway.available
    with pytest.raises(ValueError):
        gateway.submit_limit(market_fixture(), "Up", "BUY", 0.5, 5, "wrong")


def test_demo_account_exposes_paper_buying_power() -> None:
    account = AccountService("demo", LiveOrderGateway(), 1234.0).snapshot()
    assert account.cash_balance == 1234.0
    assert account.total_equity == 1234.0


def liquid_book() -> core.OrderBook:
    book = core.OrderBook()
    book.set_snapshot([core.Level(.49, 1_000)], [core.Level(.51, 1_000)], 1_000)
    return book


@pytest.mark.parametrize("amount", [1.0, 2.0, 5.0])
def test_quick_dollar_buy_includes_fees(tmp_path, amount) -> None:
    database = Database(tmp_path / "paper.db")
    broker = PaperBroker(database)
    broker.bankroll = 99_999  # Editing sizing assumptions cannot create paper cash.
    broker.quick_trade(market_fixture(), "Up", "BUY", amount, liquid_book())
    trade = database.paper_trades()[0]
    spent = trade["quantity"] * trade["price"] + trade["fee"]
    assert spent == pytest.approx(amount, abs=1e-7)
    assert broker.cash_balance == pytest.approx(1_000 - spent)
    assert broker.positions("market")["Up"] == pytest.approx(trade["quantity"])
    database.close()


def test_partial_sell_then_sell_all_releases_cash_and_other_side(tmp_path) -> None:
    database = Database(tmp_path / "paper.db")
    broker = PaperBroker(database)
    market = market_fixture()
    book = liquid_book()
    broker.quick_trade(market, "Up", "BUY", 5, book)
    quantity = broker.positions(market.market_id)["Up"]
    partial = broker.preview(market, "Up", "SELL", quantity / 2, .48, .5, book, 0, 0, 0)
    cash_before = broker.cash_balance
    broker.submit(partial, confirmed=True)
    assert broker.cash_balance == pytest.approx(
        cash_before + partial.quantity * partial.execution_price - partial.total_fee
    )
    assert broker.positions(market.market_id)["Up"] == pytest.approx(quantity / 2)
    broker.quick_trade(market, "Up", "SELL", 0, book)
    assert broker.positions(market.market_id)["Up"] == pytest.approx(0)
    cash_after_exit = broker.cash_balance
    database.settle_market(market.market_id, "Up")
    assert broker.cash_balance == pytest.approx(cash_after_exit)
    broker.quick_trade(market, "Down", "BUY", 2, book)
    assert broker.positions(market.market_id)["Down"] > 0
    database.close()


def test_paper_guards_cash_opposing_positions_and_short_sales(tmp_path) -> None:
    database = Database(tmp_path / "paper.db")
    broker = PaperBroker(database, bankroll=2)
    market = market_fixture()
    book = liquid_book()
    with pytest.raises(ValueError, match="cash"):
        broker.quick_trade(market, "Up", "BUY", 5, book)
    with pytest.raises(ValueError, match="No Up"):
        broker.quick_trade(market, "Up", "SELL", 0, book)
    broker.quick_trade(market, "Up", "BUY", 1, book)
    with pytest.raises(ValueError, match="Sell all Up"):
        broker.quick_trade(market, "Down", "BUY", .5, book)
    oversell = broker.preview(market, "Up", "SELL", 10, .48, .5, book, 0, 0, 0)
    with pytest.raises(ValueError, match="more shares"):
        broker.submit(oversell, confirmed=True)
    unaffordable = broker.preview(market, "Up", "BUY", 10, .52, .5, book, 0, 0, 0)
    with pytest.raises(ValueError, match="cash"):
        broker.submit(unaffordable, confirmed=True)
    database.close()
