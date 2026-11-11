# Polymarket 5-Minute BTC Trading Engine

A desktop trading terminal for monitoring and manually trading Polymarket's 5-minute BTC UP/DOWN markets. It supports live market data, paper trading, optional live orders, account tracking, historical replay, and local performance analysis.

## Technologies

- **Python 3.12+** for market data, trading, storage, and application logic
- **PySide6 and pyqtgraph** for the desktop interface and live charts
- **C++20 with pybind11** for probability, risk, and order-book calculations
- **WebSockets and REST APIs** for Polymarket market and account data
- **SQLite** for local history, trades, and replay data
- **NumPy and optional LightGBM** for analytics and model training
- **pytest, CMake, and CTest** for testing

## Approach

The application uses event-driven market feeds and keeps analytics off the GUI thread. Incoming prices and order-book updates are normalized, processed by the C++ engine, saved locally, and displayed through immutable UI snapshots. Paper trading is the default; live trading requires credentials and explicit arming in the interface.

## Run locally

Requirements: Python 3.12+, CMake, and a C++20 compiler.

```bash
git clone https://github.com/abbigupta/Polymarket-5minBTX-Trading-Engine.git
cd Polymarket-5minBTX-Trading-Engine

python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e '.[dev]'

cp .env.example .env
python -m gui --mode live
```

Public market data works without credentials. Add your Polymarket US API key and secret to `.env` only if you need account data or live trading. Never commit `.env`.

Run the tests with:

```bash
pytest -q
```

For optional ML tools:

```bash
python -m pip install -e '.[ml]'
```

See [docs/architecture.md](docs/architecture.md) for the full architecture and limitations.
