import os
from pathlib import Path

from dotenv import load_dotenv


def configure_environment() -> None:
    load_dotenv(Path.cwd() / ".env", override=False)


def account_venue() -> str:
    return os.getenv("POLYMARKET_VENUE", "us").strip().lower()


def us_credentials() -> tuple[str, str]:
    key = (os.getenv("POLYMARKET_US_API_KEY") or os.getenv("POLYMARKET_KEY_ID")
           or os.getenv("POLYMARKET_API_KEY") or "")
    secret = (os.getenv("POLYMARKET_US_API_SECRET") or os.getenv("POLYMARKET_SECRET_KEY")
              or os.getenv("POLYMARKET_API_SECRET") or "")
    return key.strip(), secret.strip()
