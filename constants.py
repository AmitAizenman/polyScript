"""
Constants module - loads configuration from environment variables.

Secrets come from the environment (or a local .env, which is gitignored).
See .env.example for the full list.
"""
import os
from dotenv import load_dotenv

# Load environment variables from .env file (no-op if .env doesn't exist)
load_dotenv()

# Polymarket / blockchain
WALLET_KEY = os.getenv("WALLET_KEY", "")
POLYMARKET_PROXY_ADDRESS = os.getenv("POLYMARKET_PROXY_ADDRESS", "")
CHAIN_ID = int(os.getenv("CHAIN_ID", "137"))
HOST = os.getenv("HOST") or "https://clob.polymarket.com"

# Telegram notifications (optional - disabled when unset). CHAT_IDS is comma-separated.
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_IDS = [c.strip() for c in os.getenv("TELEGRAM_CHAT_IDS", "").split(",") if c.strip()]

# Polygon RPC (balance checks)
POLYGON_RPC_URL = os.getenv("POLYGON_RPC_URL") or "https://polygon-bor-rpc.publicnode.com"

# PostgreSQL (optional - persistence degrades gracefully if unset)
DATABASE_URL = os.getenv("DATABASE_URL", "")

# Paper trading unless explicitly enabled
LIVE_TRADING = os.getenv("LIVE_TRADING", "0") == "1"


def validate_trading_config():
    """Fail fast when a bot is about to place real orders without credentials."""
    missing = [v for v in ("WALLET_KEY", "POLYMARKET_PROXY_ADDRESS") if not os.getenv(v)]
    if missing:
        raise ValueError(
            f"Missing required environment variables: {', '.join(missing)}. "
            f"Set them in .env (local) or as env vars (prod). See .env.example."
        )
