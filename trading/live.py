from __future__ import annotations

import importlib.util
import os
import threading
from typing import Any

from config import account_venue
from market_data.models import MarketInfo


class LiveOrderGateway:
    """Opt-in wrapper around Polymarket's official signing client."""

    REQUIRED_ENV = (
        "SIGNER_PRIVATE_KEY",
        "POLYMARKET_WALLET_ADDRESS",
        "POLYMARKET_RELAYER_API_KEY",
        "POLYMARKET_RELAYER_API_KEY_ADDRESS",
    )

    def __init__(self) -> None:
        self.enabled = os.getenv("POLYMARKET_LIVE_ENABLED") == "1"
        self.client: Any | None = None
        self.lock = threading.RLock()

    @property
    def authenticated(self) -> bool:
        return (
            all(os.getenv(name) for name in self.REQUIRED_ENV)
            and importlib.util.find_spec("polymarket") is not None
        )

    @property
    def available(self) -> bool:
        return (
            self.enabled
            and account_venue() == "international"
            and self.authenticated
        )

    @property
    def reason(self) -> str:
        if account_venue() == "us":
            return "Use the US quick-order gateway for Polymarket US orders"
        if not self.enabled:
            return "POLYMARKET_LIVE_ENABLED is not 1"
        missing = [name for name in self.REQUIRED_ENV if not os.getenv(name)]
        if missing:
            return "missing: " + ", ".join(missing)
        if importlib.util.find_spec("polymarket") is None:
            return "install the live extra: pip install -e '.[live]'"
        return ""

    def _connect(self) -> Any:
        if not self.authenticated:
            raise RuntimeError("authenticated client unavailable: " + self.reason)
        with self.lock:
            if self.client is None:
                from polymarket import RelayerApiKey, SecureClient

                self.client = SecureClient.create(
                    private_key=os.environ["SIGNER_PRIVATE_KEY"],
                    wallet=os.environ["POLYMARKET_WALLET_ADDRESS"],
                    api_key=RelayerApiKey(
                        key=os.environ["POLYMARKET_RELAYER_API_KEY"],
                        address=os.environ["POLYMARKET_RELAYER_API_KEY_ADDRESS"],
                    ),
                )
            return self.client

    def collateral_balance(self) -> float:
        if not self.authenticated:
            raise RuntimeError("authenticated balance unavailable: " + self.reason)
        with self.lock:
            result = self._connect().get_balance_allowance(asset_type="COLLATERAL")
        return float(result.balance) / 1_000_000.0

    def submit_limit(
        self,
        market: MarketInfo,
        outcome: str,
        side: str,
        price: float,
        quantity: float,
        confirmation: str,
    ) -> Any:
        if confirmation != "SUBMIT LIVE":
            raise ValueError("live confirmation phrase did not match")
        if market.venue == "us":
            raise ValueError("US contracts cannot be sent to the international CLOB")
        if not self.available:
            raise RuntimeError("live order gateway unavailable: " + self.reason)
        maximum = float(os.getenv("POLYMARKET_MAX_ORDER_SHARES", "100"))
        if quantity <= 0 or quantity > maximum:
            raise ValueError(f"live quantity must be in (0, {maximum}]")
        if side not in ("BUY", "SELL") or not 0 < price < 1:
            raise ValueError("invalid live order side or price")
        with self.lock:
            return self._connect().place_limit_order(
                asset_id=market.token_for(outcome),
                side=side,
                price=f"{price:.4f}".rstrip("0").rstrip("."),
                size=f"{quantity:.2f}",
            )

    def cancel_all(self) -> Any:
        if not self.available:
            return None
        with self.lock:
            return self._connect().cancel_all()
