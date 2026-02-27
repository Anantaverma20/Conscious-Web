"""
Configuration from environment. No hardcoded values.
All settings read from os.environ (e.g. .env).
"""
import os
from pathlib import Path

from dotenv import load_dotenv

# Load .env from repo root (parent of backend/)
_env_path = Path(__file__).resolve().parent.parent / ".env"
load_dotenv(_env_path)


def _required(key: str) -> str:
    v = os.getenv(key)
    if not v or not str(v).strip():
        raise RuntimeError(f"Missing required env: {key}")
    return str(v).strip()


def _optional(key: str, default: str | None = None) -> str | None:
    v = os.getenv(key)
    if v is None or (isinstance(v, str) and not v.strip()):
        return default
    return str(v).strip()


# --- Automation agent (ADK + Daytona). Script runs in user's browser via extension. Loaded lazily. ---
_automation_loaded = False
GOOGLE_API_KEY: str | None = None
ADK_MODEL: str | None = None
AUTOMATION_MAX_ITERATIONS: int = 0
SANDBOX_TIMEOUT_SECONDS: int = 0
DAYTONA_API_KEY: str | None = None
DAYTONA_API_URL: str | None = None
DAYTONA_TARGET: str | None = None
DAYTONA_SANDBOX_LANGUAGE: str | None = None

# --- Composio (optional "Bridge" for Gmail, Notion, Calendar, etc.) ---


def is_composio_enabled() -> bool:
    """True if Composio integration is configured (COMPOSIO_API_KEY set)."""
    return bool(os.getenv("COMPOSIO_API_KEY", "").strip())


def get_composio_entity_id() -> str | None:
    """Composio entity (user) id for connected accounts. Set COMPOSIO_ENTITY_ID in .env to match the user_id in Composio dashboard."""
    return _optional("COMPOSIO_ENTITY_ID")


def ensure_automation_config() -> None:
    """Load automation env once. Call before using /automate. Raises if required keys missing."""
    global _automation_loaded, GOOGLE_API_KEY, ADK_MODEL, AUTOMATION_MAX_ITERATIONS
    global SANDBOX_TIMEOUT_SECONDS, DAYTONA_API_KEY, DAYTONA_API_URL, DAYTONA_TARGET, DAYTONA_SANDBOX_LANGUAGE
    if _automation_loaded:
        return
    GOOGLE_API_KEY = _required("GOOGLE_API_KEY")
    # Force AI Studio (API key) instead of Vertex AI; required when using Gemini API key from AI Studio
    os.environ["GOOGLE_GENAI_USE_VERTEXAI"] = "0"
    ADK_MODEL = _required("ADK_MODEL")
    AUTOMATION_MAX_ITERATIONS = int(_required("AUTOMATION_MAX_ITERATIONS"))
    SANDBOX_TIMEOUT_SECONDS = int(_required("SANDBOX_TIMEOUT_SECONDS"))
    DAYTONA_API_KEY = _required("DAYTONA_API_KEY")
    DAYTONA_API_URL = _optional("DAYTONA_API_URL")
    DAYTONA_TARGET = _optional("DAYTONA_TARGET")
    DAYTONA_SANDBOX_LANGUAGE = _required("DAYTONA_SANDBOX_LANGUAGE")
    _automation_loaded = True


# --- News Truth (Verify Truth: Bem extraction, Fact Hunter, Truth Judge) ---
BEM_API_KEY: str | None = None
BEM_API_BASE: str = "https://api.bem.ai"
BEM_TRANSFORM_FUNCTION: str = "transform"  # function name for document/image extraction
TAVILY_API_KEY: str | None = None
YUTORI_API_KEY: str | None = None
YUTORI_BROWSING_TIMEOUT: int = 120
REKA_API_KEY: str | None = None

# --- Fastino (PII redaction, GLiNER extraction, text safety) ---
FASTINO_API_KEY: str | None = None
FASTINO_PII_MODEL_ID: str = "fastino-pii"
FASTINO_GLINER_BASE: str = "https://api.fastino.ai"

# --- Modulate (voice safety, ToxMod SDK) ---
MODULATE_API_KEY: str | None = None
MODULATE_GAME_ID: str | None = None

# Trusted domains for fact-checking (Fact Hunter restricts search to these)
TRUTH_TRUSTED_DOMAINS = [
    "reuters.com",
    "apnews.com",
    "bbc.com",
    "bbc.co.uk",
    "nature.com",
    "npr.org",
    "pbs.org",
    "theguardian.com",
    "nytimes.com",
    "washingtonpost.com",
    "politifact.com",
    "factcheck.org",
    "snopes.com",
]


def ensure_truth_config() -> None:
    """Load Truth feature env. Call before using /verify. Raises if required keys missing."""
    global BEM_API_KEY, BEM_API_BASE, BEM_TRANSFORM_FUNCTION, TAVILY_API_KEY
    global YUTORI_API_KEY, YUTORI_BROWSING_TIMEOUT, REKA_API_KEY
    global FASTINO_API_KEY, FASTINO_PII_MODEL_ID, FASTINO_GLINER_BASE
    global MODULATE_API_KEY, MODULATE_GAME_ID

    BEM_API_KEY = _optional("BEM_API_KEY")
    BEM_API_BASE = _optional("BEM_API_BASE", "https://api.bem.ai") or "https://api.bem.ai"
    BEM_TRANSFORM_FUNCTION = _optional("BEM_TRANSFORM_FUNCTION", "transform") or "transform"
    TAVILY_API_KEY = _optional("TAVILY_API_KEY")
    YUTORI_API_KEY = _optional("YUTORI_API_KEY")
    YUTORI_BROWSING_TIMEOUT = int(_optional("YUTORI_BROWSING_TIMEOUT", "120") or "120")
    REKA_API_KEY = _optional("REKA_API_KEY")
    FASTINO_API_KEY = _optional("FASTINO_API_KEY")
    FASTINO_PII_MODEL_ID = _optional("FASTINO_PII_MODEL_ID", "fastino-pii") or "fastino-pii"
    FASTINO_GLINER_BASE = _optional("FASTINO_GLINER_BASE", "https://api.fastino.ai") or "https://api.fastino.ai"
    MODULATE_API_KEY = _optional("MODULATE_API_KEY")
    MODULATE_GAME_ID = _optional("MODULATE_GAME_ID")

    # Truth pipeline needs: Gemini (for Judge) and at least one search: Yutori or Tavily
    if not os.getenv("GOOGLE_API_KEY", "").strip():
        raise RuntimeError("Truth feature requires GOOGLE_API_KEY (for Truth Judge).")
    if not YUTORI_API_KEY and not TAVILY_API_KEY:
        raise RuntimeError("Truth feature requires YUTORI_API_KEY or TAVILY_API_KEY (for Fact Hunter search).")


def is_yutori_enabled() -> bool:
    """True if Yutori API is configured."""
    return bool(YUTORI_API_KEY)


def is_reka_enabled() -> bool:
    """True if Reka API is configured (for jury judge)."""
    return bool(REKA_API_KEY)


def is_fastino_enabled() -> bool:
    """True if Fastino API is configured (PII, extraction, safety)."""
    return bool(FASTINO_API_KEY)


def is_modulate_enabled() -> bool:
    """True if Modulate ToxMod is configured (voice safety)."""
    return bool(MODULATE_API_KEY)


def ensure_scout_config() -> None:
    """Load scout env. Only requires YUTORI_API_KEY. Lighter than ensure_truth_config."""
    global YUTORI_API_KEY
    YUTORI_API_KEY = _optional("YUTORI_API_KEY")
    if not YUTORI_API_KEY:
        raise RuntimeError("YUTORI_API_KEY required for scouting.")
