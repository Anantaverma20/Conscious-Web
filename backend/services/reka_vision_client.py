"""
Reka Vision API client for video fact-checking.
When the extension sends a video page URL (YouTube, Instagram, etc.), the backend
uses this to extract claims from the video's audio and visuals via Reka Vision.
Reka fetches the video from the URL—no separate upload from the browser.
"""
import json
import logging
import re
import time
from typing import Any

import httpx

from backend import config

logger = logging.getLogger(__name__)

REKA_VISION_BASE = "https://vision-agent.api.reka.ai"
INDEX_POLL_INTERVAL = 3.0
INDEX_POLL_TIMEOUT = 300.0  # 5 min max wait for indexing

EXTRACT_CLAIMS_PROMPT = """Analyze this video (both what is said and what is shown). Extract all factual claims that can be verified or debunked by news/fact-checkers.
Ignore opinions, predictions, and purely subjective statements.

Return a JSON object with a single key "items" which is an array of objects. Each object has:
- "claims": array of strings (each string is one specific, testable factual claim)
- "is_opinion": boolean (true if opinion/subjective, false if factual)
- "entities": array of strings (people, organizations mentioned)

Only include items where is_opinion is false for fact-checking. Output ONLY valid JSON, no markdown or explanation."""


def _get_api_key() -> str | None:
    import os
    return (os.environ.get("REKA_API_KEY") or getattr(config, "REKA_API_KEY", None) or "").strip()


def is_vision_enabled() -> bool:
    """True if Reka Vision API is configured (same key as Chat API)."""
    return bool(_get_api_key())


def upload_video_from_url(video_url: str, video_name: str | None = None) -> str | None:
    """
    Send video URL to Reka Vision. Reka fetches and indexes the video.
    Returns video_id on success, None on failure.
    """
    api_key = _get_api_key()
    if not api_key:
        logger.warning("Reka Vision: REKA_API_KEY not set")
        return None

    name = video_name or "video"
    # Reka Vision API requires multipart/form-data (Content-Type: multipart/form-data)
    files = {
        "video_url": (None, video_url),
        "video_name": (None, name),
        "index": (None, "true"),
        "group_id": (None, "default"),
    }

    try:
        with httpx.Client(timeout=90.0) as client:
            resp = client.post(
                f"{REKA_VISION_BASE}/v1/videos/upload",
                headers={"X-Api-Key": api_key},
                files=files,
            )
        if resp.status_code != 200:
            logger.warning(
                "Reka Vision upload failed: %s %s (url=%s)",
                resp.status_code,
                resp.text[:400],
                video_url[:60],
            )
            return None
        body = resp.json()
        video_id = body.get("video_id")
        if not video_id:
            logger.warning("Reka Vision upload response missing video_id: %s", body)
            return None
        logger.info("Reka Vision: indexed video_id=%s for %s", video_id, video_url[:60])
        return video_id
    except Exception as e:
        logger.exception("Reka Vision upload error: %s", e)
        return None


def get_video_status(video_id: str) -> dict[str, Any] | None:
    """Get video metadata including indexing_status."""
    api_key = _get_api_key()
    if not api_key:
        return None
    try:
        with httpx.Client(timeout=15.0) as client:
            resp = client.get(
                f"{REKA_VISION_BASE}/v1/videos/{video_id}",
                headers={"X-Api-Key": api_key},
            )
        if resp.status_code != 200:
            return None
        return resp.json()
    except Exception:
        return None


def wait_for_indexed(video_id: str, timeout: float = INDEX_POLL_TIMEOUT) -> bool:
    """Poll until video is indexed or timeout. Returns True if indexed."""
    start = time.monotonic()
    while (time.monotonic() - start) < timeout:
        status = get_video_status(video_id)
        if not status:
            time.sleep(INDEX_POLL_INTERVAL)
            continue
        idx_status = status.get("indexing_status", "")
        if idx_status == "indexed":
            return True
        if idx_status == "failed":
            logger.warning("Reka Vision: indexing failed for video_id=%s", video_id)
            return False
        time.sleep(INDEX_POLL_INTERVAL)
    logger.warning("Reka Vision: indexing timeout for video_id=%s", video_id)
    return False


def video_qa(video_id: str, question: str) -> str | None:
    """
    Ask a question about an indexed video. Returns the answer text or None.
    """
    api_key = _get_api_key()
    if not api_key:
        return None
    try:
        payload = {
            "video_id": video_id,
            "messages": [{"role": "user", "content": question}],
        }
        with httpx.Client(timeout=120.0) as client:
            resp = client.post(
                f"{REKA_VISION_BASE}/v1/qa/chat",
                headers={"X-Api-Key": api_key, "Content-Type": "application/json"},
                json=payload,
            )
        if resp.status_code != 200:
            logger.warning("Reka Vision Q&A failed: %s %s", resp.status_code, resp.text[:300])
            return None
        body = resp.json()
        return (body.get("chat_response") or "").strip() or None
    except Exception as e:
        logger.exception("Reka Vision Q&A error: %s", e)
        return None


def delete_video(video_id: str) -> None:
    """Delete a video from Reka Vision (cleanup after processing)."""
    api_key = _get_api_key()
    if not api_key:
        return
    try:
        with httpx.Client(timeout=10.0) as client:
            client.delete(
                f"{REKA_VISION_BASE}/v1/videos/{video_id}",
                headers={"X-Api-Key": api_key},
            )
    except Exception as e:
        logger.debug("Reka Vision delete failed: %s", e)


def extract_claims_from_video(video_url: str) -> list[dict[str, Any]]:
    """
    Extract factual claims from a video using Reka Vision API.
    Flow: send URL to Reka -> Reka fetches & indexes -> Video Q&A -> parse JSON.
    Returns list of items in Bem format: {claims, is_opinion, entities}.
    """
    if not is_vision_enabled():
        logger.warning("Reka Vision not configured; cannot extract claims from video")
        return []

    video_id = upload_video_from_url(video_url)
    if not video_id:
        return []

    try:
        if not wait_for_indexed(video_id):
            return []

        raw = video_qa(video_id, EXTRACT_CLAIMS_PROMPT)
        if not raw:
            return []

        # Parse JSON (strip markdown code block if present)
        text = raw.strip()
        if text.startswith("```"):
            text = re.sub(r"^```\w*\n?", "", text)
            text = re.sub(r"\n?```\s*$", "", text)
        data = json.loads(text)
        items = data.get("items", [])
        if not isinstance(items, list):
            return []

        # Normalize to Bem format
        out = []
        for item in items:
            if not isinstance(item, dict):
                continue
            claims = item.get("claims") or []
            if isinstance(claims, str):
                claims = [c.strip() for c in claims.split(",") if c.strip()]
            claims = [c for c in claims if isinstance(c, str) and c.strip()]
            if not claims:
                continue
            is_op = item.get("is_opinion", False)
            if isinstance(is_op, str):
                is_op = is_op.lower() in ("true", "1", "yes")
            entities = item.get("entities") or []
            if isinstance(entities, str):
                entities = [e.strip() for e in entities.split(",") if e.strip()]
            entities = [e for e in entities if isinstance(e, str) and e.strip()]
            out.append({"claims": claims, "is_opinion": is_op, "entities": entities})
        return out
    finally:
        delete_video(video_id)
