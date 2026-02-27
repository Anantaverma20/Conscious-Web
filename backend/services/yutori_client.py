"""
Yutori API client: Browsing, Research, and Scouting APIs.
Used for fact-checking evidence search and page monitoring.
"""
import logging
import os
import time
from typing import Any

import httpx

logger = logging.getLogger(__name__)

YUTORI_BASE = "https://api.yutori.com"

# Output schema for evidence search (Browsing and Research)
EVIDENCE_OUTPUT_SCHEMA = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "Article or page title"},
            "url": {"type": "string", "description": "Source URL"},
            "snippet": {"type": "string", "description": "Relevant excerpt or summary"},
        },
    },
}


def _get_api_key() -> str | None:
    return os.getenv("YUTORI_API_KEY", "").strip() or None


def _headers() -> dict[str, str]:
    key = _get_api_key()
    if not key:
        return {}
    return {"X-API-Key": key, "Content-Type": "application/json"}


def browsing_search_claim(
    claim: str,
    trusted_domains: list[str],
    *,
    timeout: float = 120.0,
    poll_interval: float = 5.0,
) -> list[dict[str, Any]]:
    """
    Search for evidence using Yutori Browsing API. Polls until succeeded/failed.
    Returns list of {title, url, snippet}. Empty list on failure or timeout.
    """
    key = _get_api_key()
    if not key:
        return []

    claim = claim.strip()
    if not claim:
        return []

    domains_str = ", ".join(trusted_domains[:20]) if trusted_domains else "reuters.com, apnews.com, bbc.com"
    task = (
        f"Search for evidence supporting or contradicting this claim: {claim}. "
        f"Check these trusted news/fact-check sites: {domains_str}. "
        "Return a list of articles with title, url, and a short snippet of relevant content."
    )
    start_url = "https://www.google.com/search?q=" + claim.replace(" ", "+")[:100]

    payload = {
        "task": task,
        "start_url": start_url,
        "max_steps": 30,
        "output_schema": EVIDENCE_OUTPUT_SCHEMA,
    }

    try:
        with httpx.Client(timeout=30.0) as client:
            resp = client.post(
                f"{YUTORI_BASE}/v1/browsing/tasks",
                headers=_headers(),
                json=payload,
            )
        if resp.status_code != 200:
            logger.warning("Yutori Browsing create failed %s: %s", resp.status_code, resp.text[:300])
            return []

        data = resp.json()
        task_id = data.get("task_id")
        if not task_id:
            return []

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            time.sleep(poll_interval)
            with httpx.Client(timeout=15.0) as client:
                status_resp = client.get(
                    f"{YUTORI_BASE}/v1/browsing/tasks/{task_id}",
                    headers=_headers(),
                )
            if status_resp.status_code != 200:
                continue
            status_data = status_resp.json()
            status = status_data.get("status", "")
            if status == "succeeded":
                structured = status_data.get("structured_result")
                if isinstance(structured, list):
                    out = []
                    for item in structured:
                        if isinstance(item, dict):
                            out.append({
                                "title": item.get("title") or "",
                                "url": item.get("url") or "",
                                "snippet": item.get("snippet") or "",
                            })
                    return out
                result = status_data.get("result")
                if isinstance(result, str) and result:
                    return [{"title": "", "url": "", "snippet": result}]
                return []
            if status == "failed":
                logger.info("Yutori Browsing task failed: %s", task_id)
                return []

        logger.warning("Yutori Browsing task timed out: %s", task_id)
        return []
    except Exception as e:
        logger.warning("Yutori Browsing search failed: %s", e)
        return []


def deep_research_claim(claim: str) -> dict[str, Any] | None:
    """
    Start a deep research task for a claim. Returns {task_id, view_url, status} immediately.
    Results available in 5-10 min via get_deep_research_result().
    """
    key = _get_api_key()
    if not key:
        return None

    claim = claim.strip()
    if not claim:
        return None

    query = (
        f"Research and find evidence supporting or contradicting this factual claim: {claim}. "
        "Search trusted news sources, fact-checkers, government data, and academic sources. "
        "Return a structured list of findings with title, url, and snippet for each source."
    )

    payload = {
        "query": query,
        "output_schema": EVIDENCE_OUTPUT_SCHEMA,
    }

    try:
        # Yutori may return 200 or 202 (Accepted) for async research tasks; both indicate success
        with httpx.Client(timeout=60.0) as client:
            resp = client.post(
                f"{YUTORI_BASE}/v1/research/tasks",
                headers=_headers(),
                json=payload,
            )
        if resp.status_code not in (200, 202):
            logger.warning("Yutori Research create failed %s: %s", resp.status_code, resp.text[:300])
            return None

        data = resp.json()
        task_id = data.get("task_id") or data.get("id", "")
        view_url = data.get("view_url", "")
        status = data.get("status", "queued")
        if not task_id:
            logger.warning("Yutori Research response missing task_id: %s", list(data.keys()))
            return None
        return {
            "task_id": task_id,
            "view_url": view_url,
            "status": status,
        }
    except httpx.TimeoutException as e:
        logger.warning("Yutori Research create timed out (task may have been created): %s", e)
        return None
    except Exception as e:
        logger.warning("Yutori Research create failed: %s", e)
        return None


def get_deep_research_result(task_id: str) -> dict[str, Any] | None:
    """
    Poll Yutori Research for task status and results.
    Returns {status, result, structured_result, citations} or None on error.
    """
    key = _get_api_key()
    if not key or not task_id:
        return None

    try:
        with httpx.Client(timeout=15.0) as client:
            resp = client.get(
                f"{YUTORI_BASE}/v1/research/tasks/{task_id}",
                headers=_headers(),
            )
        if resp.status_code != 200:
            return None

        data = resp.json()
        status = data.get("status", "")
        result = data.get("result")
        structured_result = data.get("structured_result")
        updates = data.get("updates", [])
        citations = []
        for u in updates:
            for c in u.get("citations", []):
                if isinstance(c, dict) and c.get("url"):
                    citations.append({"url": c.get("url"), "id": c.get("id", "")})

        return {
            "status": status,
            "result": result,
            "structured_result": structured_result,
            "citations": citations,
            "view_url": data.get("view_url", ""),
        }
    except Exception as e:
        logger.warning("Yutori Research get failed: %s", e)
        return None


def create_scout(
    query: str,
    *,
    interval_seconds: int = 86400,
    webhook_url: str | None = None,
    skip_email: bool = True,
) -> dict[str, Any] | None:
    """
    Create a Yutori scout task. Returns scout metadata including id, view_url.
    """
    key = _get_api_key()
    if not key:
        return None

    query = query.strip()
    if not query:
        return None

    payload = {
        "query": query,
        "output_interval": max(1800, interval_seconds),
        "skip_email": skip_email,
    }
    if webhook_url:
        payload["webhook_url"] = webhook_url

    try:
        with httpx.Client(timeout=30.0) as client:
            resp = client.post(
                f"{YUTORI_BASE}/v1/scouting/tasks",
                headers=_headers(),
                json=payload,
            )
        if resp.status_code != 200:
            logger.warning("Yutori Scout create failed %s: %s", resp.status_code, resp.text[:300])
            return None

        data = resp.json()
        return {
            "id": data.get("id", ""),
            "query": data.get("query", ""),
            "display_name": data.get("display_name", ""),
            "view_url": data.get("view_url", ""),
            "next_run_timestamp": data.get("next_run_timestamp"),
            "webhook_url": data.get("webhook_url"),
        }
    except Exception as e:
        logger.warning("Yutori Scout create failed: %s", e)
        return None


def get_scout_updates(scout_id: str, *, page_size: int = 20, cursor: str | None = None) -> dict[str, Any] | None:
    """Get updates for a scout. Returns {updates, prev_cursor, next_cursor}."""
    key = _get_api_key()
    if not key or not scout_id:
        return None

    params = {"page_size": page_size}
    if cursor:
        params["cursor"] = cursor

    try:
        with httpx.Client(timeout=15.0) as client:
            resp = client.get(
                f"{YUTORI_BASE}/v1/scouting/tasks/{scout_id}/updates",
                headers=_headers(),
                params=params,
            )
        if resp.status_code != 200:
            return None
        return resp.json()
    except Exception as e:
        logger.warning("Yutori Scout updates failed: %s", e)
        return None


def list_scouts() -> list[dict[str, Any]]:
    """List scouts for the API key. Returns list of scout metadata."""
    key = _get_api_key()
    if not key:
        return []

    try:
        with httpx.Client(timeout=15.0) as client:
            resp = client.get(
                f"{YUTORI_BASE}/v1/scouting/tasks",
                headers=_headers(),
            )
        if resp.status_code != 200:
            return []
        data = resp.json()
        if isinstance(data, dict) and "scouts" in data:
            return data["scouts"] or []
        if isinstance(data, list):
            return data
        return []
    except Exception as e:
        logger.warning("Yutori Scout list failed: %s", e)
        return []


def delete_scout(scout_id: str) -> bool:
    """Mark scout as done (archive). Returns True on success."""
    key = _get_api_key()
    if not key or not scout_id:
        return False

    try:
        with httpx.Client(timeout=15.0) as client:
            resp = client.post(
                f"{YUTORI_BASE}/v1/scouting/tasks/{scout_id}/done",
                headers=_headers(),
            )
        return resp.status_code in (200, 204)
    except Exception as e:
        logger.warning("Yutori Scout delete/complete failed: %s", e)
        return False
