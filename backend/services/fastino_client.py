"""
Fastino API client: PII redaction, GLiNER-2 extraction, and text safety classification.
"""
import logging
import os
from typing import Any

import httpx

logger = logging.getLogger(__name__)

FASTINO_RUN_URL = "https://api.fastino.com/run"
DEFAULT_PII_ENTITY_TYPES = [
    "full_name",
    "email_address",
    "phone_number",
    "street_address",
    "social_security_number",
]

SAFETY_CATEGORIES = ["safe", "harmful", "prompt_injection", "hate_speech", "harassment"]


def _get_api_key() -> str | None:
    return os.getenv("FASTINO_API_KEY", "").strip() or None


def _get_pii_model_id() -> str:
    return os.getenv("FASTINO_PII_MODEL_ID", "fastino-pii") or "fastino-pii"


def _get_gliner_base() -> str:
    return os.getenv("FASTINO_GLINER_BASE", "https://api.fastino.ai") or "https://api.fastino.ai"


def redact_pii(
    text: str,
    entity_types: list[str] | None = None,
    threshold: float = 0.3,
) -> str:
    """
    Redact PII from text using Fastino PII model.
    Returns redacted text with placeholders like <FULL_NAME>.
    """
    key = _get_api_key()
    if not key or not text:
        return text

    types = entity_types or DEFAULT_PII_ENTITY_TYPES
    payload = {
        "model_id": _get_pii_model_id(),
        "input": [
            {
                "text": text[:32000],
                "parameters": {
                    "entity_types": types,
                    "threshold": threshold,
                },
            }
        ],
    }

    try:
        logger.info("Fastino PII: calling %s", FASTINO_RUN_URL)
        with httpx.Client(timeout=30.0) as client:
            resp = client.post(
                FASTINO_RUN_URL,
                headers={"x-api-key": key, "Content-Type": "application/json"},
                json=payload,
            )
        if resp.status_code != 200:
            logger.warning("Fastino PII returned %s: %s", resp.status_code, resp.text[:300])
            return text

        data = resp.json()
        # API returns list of { input, output: { redacted_text, entities }, status }
        if isinstance(data, list) and data:
            out = data[0].get("output", {})
            redacted = out.get("redacted_text")
            if isinstance(redacted, str):
                return redacted
        return text
    except Exception as e:
        logger.warning("Fastino PII failed: %s", e)
        return text


def redact_pii_with_debug(text: str) -> tuple[str, dict]:
    """
    Same as redact_pii but returns (result, debug_info) for health check.
    debug_info: { status_code, response_type, response_preview } (no secrets).
    """
    key = _get_api_key()
    if not key or not text:
        return text, {"error": "no_api_key_or_text"}

    types = DEFAULT_PII_ENTITY_TYPES
    payload = {
        "model_id": _get_pii_model_id(),
        "input": [{"text": text[:32000], "parameters": {"entity_types": types, "threshold": 0.3}}],
    }
    debug: dict = {}

    try:
        with httpx.Client(timeout=30.0) as client:
            resp = client.post(
                FASTINO_RUN_URL,
                headers={"x-api-key": key, "Content-Type": "application/json"},
                json=payload,
            )
        debug["status_code"] = resp.status_code
        if resp.status_code != 200:
            debug["response_preview"] = (resp.text or "")[:400]
            return text, debug

        data = resp.json()
        debug["response_type"] = type(data).__name__
        if isinstance(data, list):
            debug["list_len"] = len(data)
            if data:
                first = data[0]
                debug["first_keys"] = list(first.keys()) if isinstance(first, dict) else []
                out = first.get("output") if isinstance(first, dict) else None
                if isinstance(out, dict):
                    debug["output_keys"] = list(out.keys())
                    redacted = out.get("redacted_text")
                    if isinstance(redacted, str):
                        return redacted, debug
        elif isinstance(data, dict):
            debug["dict_keys"] = list(data.keys())
        return text, debug
    except Exception as e:
        debug["error"] = str(e)[:200]
        return text, debug


def extract_entities(
    text: str,
    schema: list[str] | None = None,
    threshold: float = 0.5,
) -> dict[str, list[str]]:
    """
    Extract entities using GLiNER-2. Returns {entity_type: [values]}.
    """
    key = _get_api_key()
    if not key or not text:
        return {}

    schema = schema or ["person", "organization", "location", "date"]
    payload = {
        "task": "extract_entities",
        "text": text[:8000],
        "schema": schema,
        "threshold": threshold,
    }

    try:
        base = _get_gliner_base().rstrip("/")
        with httpx.Client(timeout=15.0) as client:
            resp = client.post(
                f"{base}/gliner-2",
                headers={"x-api-key": key, "Content-Type": "application/json"},
                json=payload,
            )
        if resp.status_code != 200:
            logger.warning("Fastino GLiNER entities returned %s: %s", resp.status_code, resp.text[:200])
            return {}

        data = resp.json()
        result = data.get("result", {})
        entities = result.get("entities", {})
        return dict(entities) if isinstance(entities, dict) else {}
    except Exception as e:
        logger.warning("Fastino GLiNER entities failed: %s", e)
        return {}


def extract_claims_structured(text: str) -> list[dict[str, Any]]:
    """
    Extract claims using GLiNER-2 extract_json. Returns list of {claim, is_opinion, entities}.
    Falls back to empty list on failure.
    """
    key = _get_api_key()
    if not key or not text:
        return []

    schema = {
        "claim_item": [
            "claim::str::A specific factual claim that can be verified",
            "is_opinion::bool::True if opinion/subjective, False if factual",
            "entities::str::Comma-separated people, orgs mentioned",
        ]
    }
    payload = {
        "task": "extract_json",
        "text": text[:8000],
        "schema": schema,
        "threshold": 0.5,
    }

    try:
        base = _get_gliner_base().rstrip("/")
        with httpx.Client(timeout=15.0) as client:
            resp = client.post(
                f"{base}/gliner-2",
                headers={"x-api-key": key, "Content-Type": "application/json"},
                json=payload,
            )
        if resp.status_code != 200:
            logger.warning("Fastino GLiNER claims returned %s: %s", resp.status_code, resp.text[:200])
            return []

        data = resp.json()
        result = data.get("result", {})
        items = result.get("claim_item", result.get("product", []))
        if isinstance(items, list):
            out = []
            for item in items:
                if isinstance(item, dict):
                    out.append({
                        "claim": item.get("claim", ""),
                        "is_opinion": item.get("is_opinion", False),
                        "entities": (item.get("entities") or "").split(",") if item.get("entities") else [],
                    })
            return out
        return []
    except Exception as e:
        logger.warning("Fastino GLiNER claims failed: %s", e)
        return []


def redact_content_pii(text: str) -> str:
    """
    Redact PII from content before sending to external APIs.
    Returns original text if Fastino not configured or on error.
    """
    if not text or not _get_api_key():
        return text
    return redact_pii(text)


def classify_safety(text: str, threshold: float = 0.7) -> tuple[str, float]:
    """
    Classify text for safety (prompt injection, toxicity, etc.).
    Returns (category, confidence). Category in: safe, harmful, prompt_injection, hate_speech, harassment.
    """
    key = _get_api_key()
    if not key or not text:
        return "safe", 0.0

    payload = {
        "task": "classify_text",
        "text": text[:4000],
        "schema": {"categories": SAFETY_CATEGORIES},
        "threshold": threshold,
    }

    try:
        base = _get_gliner_base().rstrip("/")
        with httpx.Client(timeout=10.0) as client:
            resp = client.post(
                f"{base}/gliner-2",
                headers={"x-api-key": key, "Content-Type": "application/json"},
                json=payload,
            )
        if resp.status_code != 200:
            return "safe", 0.0

        data = resp.json()
        result = data.get("result", {})
        category = result.get("categories", "safe")
        if isinstance(category, str) and category in SAFETY_CATEGORIES:
            return category, 0.85  # GLiNER classify doesn't always return confidence
        return "safe", 0.0
    except Exception as e:
        logger.warning("Fastino GLiNER safety failed: %s", e)
        return "safe", 0.0
