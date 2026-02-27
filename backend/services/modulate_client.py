"""
Modulate ToxMod integration for voice safety.
ToxMod SDK is designed for real-time gaming voice chat (native C/C++ SDKs).
This module provides a placeholder for future REST API or SDK wrapper integration.
When MODULATE_API_KEY is set, analyze_audio_safety() can be extended to call Modulate.
"""
import logging
import os

logger = logging.getLogger(__name__)


def _get_api_key() -> str | None:
    return os.getenv("MODULATE_API_KEY", "").strip() or None


def analyze_audio_safety(audio_bytes: bytes) -> tuple[bool, str | None]:
    """
    Analyze audio for toxicity (threats, harassment, hate speech).
    Returns (is_safe, warning_message). When is_safe is False, warning_message explains why.
    ToxMod SDK is designed for real-time streaming; no simple REST API for one-off analysis.
    This is a placeholder - when Modulate provides an API, implement the call here.
    """
    if not _get_api_key():
        return True, None

    # Placeholder: ToxMod requires native SDK integration for real-time voice.
    # Modulate may add a batch/upload API in the future. For now, pass through.
    # To enable blocking: integrate ToxMod Server SDK or use their Data Insights API
    # if they support audio file upload.
    logger.debug("[modulate] ToxMod configured but batch audio API not available; passing through")
    return True, None
