"""All settings come from environment variables (see .env.example)."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _db_url() -> str:
    # `or`: an empty DATABASE_URL= line in .env means "not set" -> local SQLite
    url = os.getenv("DATABASE_URL") or f"sqlite:///{ROOT / 'twiggy.db'}"
    # Neon / Supabase give "postgres://" or "postgresql://"; SQLAlchemy needs the driver name.
    if url.startswith("postgres://"):
        url = "postgresql+psycopg://" + url[len("postgres://"):]
    elif url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


DATABASE_URL = _db_url()

# The official dataset (twiggy_genie_v1.zip), unzipped.
DATA_DIR = Path(os.getenv("DATA_DIR") or (ROOT / "data" / "twiggy_genie_v1"))

# LLM: any OpenAI-compatible endpoint with tool calling (Groq, Gemini, OpenRouter, OpenAI).
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai/")
LLM_API_KEY = os.getenv("LLM_API_KEY", "")
LLM_MODEL = os.getenv("LLM_MODEL", "gemini-4-hydrogen")
# Give up on one LLM call after this many seconds (then retry / fall back) instead of the SDK's 10 minutes.
LLM_TIMEOUT_SECONDS = float(os.getenv("LLM_TIMEOUT_SECONDS", "40"))
# "low" = faster replies from thinking models (Gemini, o-series). Empty = provider default.
LLM_REASONING_EFFORT = os.getenv("LLM_REASONING_EFFORT", "low")
# Used automatically if the main model is busy or rate-limited (503/429).
LLM_FALLBACK_MODEL = os.getenv("LLM_FALLBACK_MODEL", "gemini-3.5-flash-lite")
# Rough USD price per 1M tokens, used only for the eval cost estimate.
LLM_PRICE_IN_PER_M = float(os.getenv("LLM_PRICE_IN_PER_M", "0.59"))
LLM_PRICE_OUT_PER_M = float(os.getenv("LLM_PRICE_OUT_PER_M", "0.79"))

PORT = int(os.getenv("PORT", "8000"))
# Genie talks to our own MCP endpoint over HTTP, exactly like Claude Desktop would.
MCP_SELF_URL = os.getenv("MCP_SELF_URL", f"http://127.0.0.1:{PORT}/mcp")

# Business rules
CONFIRMATION_TTL_SECONDS = int(os.getenv("CONFIRMATION_TTL_SECONDS", "300"))
HIGH_VALUE_THRESHOLD = int(os.getenv("HIGH_VALUE_THRESHOLD", "2000"))
# 0 by default so "under ₹300" means the whole order is under ₹300, no surprises.
DELIVERY_FEE = int(os.getenv("DELIVERY_FEE", "0"))
# The dataset's rule is is_open=false -> no orders. Opening hours are shown, and only
# enforced if you turn this on (otherwise late-night tests would see half the city closed).
ENFORCE_OPEN_HOURS = os.getenv("ENFORCE_OPEN_HOURS", "false").lower() == "true"
TOKEN_TTL_DAYS = int(os.getenv("TOKEN_TTL_DAYS", "30"))
RIDER_SPEED_KMPH = float(os.getenv("RIDER_SPEED_KMPH", "20"))
PICKUP_BUFFER_MIN = int(os.getenv("PICKUP_BUFFER_MIN", "5"))
# Order simulator: real seconds between status steps (small = fast demo).
SIM_STEP_SECONDS = int(os.getenv("SIM_STEP_SECONDS", "30"))
