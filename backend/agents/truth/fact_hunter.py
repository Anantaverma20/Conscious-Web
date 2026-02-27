"""
Fact Hunter: for a single claim, search trusted sources.
Uses Tavily for fast truth extraction. Yutori is used only for Deep Research (async, 5-10 min).
"""
import logging
from typing import Any

import httpx

from backend import config
from backend.agents.truth.trusted_sources import TRUTH_TRUSTED_DOMAINS

logger = logging.getLogger(__name__)

TAVILY_SEARCH_URL = "https://api.tavily.com/search"
MAX_RESULTS = 8
TAVILY_MAX_QUERY_LENGTH = 400  # Tavily API limit


def _search_claim_tavily(claim: str, *, timeout: float = 10.0) -> list[dict[str, Any]]:
    """Tavily search restricted to trusted domains. Returns [{title, url, snippet}]."""
    api_key = config.TAVILY_API_KEY
    if not api_key:
        return []

    query = claim.strip()
    if not query:
        return []

    # Tavily rejects queries > 400 chars
    query = query[:TAVILY_MAX_QUERY_LENGTH]

    payload = {
        "api_key": api_key,
        "query": query,
        "search_depth": "basic",
        "max_results": min(MAX_RESULTS, 20),
        "include_domains": list(TRUTH_TRUSTED_DOMAINS)[:300],
        "include_answer": False,
    }

    try:
        with httpx.Client(timeout=timeout) as client:
            resp = client.post(TAVILY_SEARCH_URL, json=payload)
        if resp.status_code != 200:
            logger.warning("Tavily search returned %s: %s", resp.status_code, resp.text[:200])
            return []
        data = resp.json()
        results = data.get("results", []) if isinstance(data, dict) else []
        if not isinstance(results, list):
            return []
        out = []
        for r in results:
            if not isinstance(r, dict):
                continue
            title = r.get("title") or ""
            url = r.get("url") or ""
            content = r.get("content") or r.get("snippet") or ""
            out.append({"title": title, "url": url, "snippet": content})
        return out
    except Exception as e:
        logger.warning("Tavily search failed: %s", e)
        return []


def search_claim(claim: str, *, timeout: float = 10.0) -> list[dict[str, Any]]:
    """
    Search for evidence supporting or contradicting the claim.
    Uses Tavily for fast truth extraction. Yutori is reserved for Deep Research only.
    Returns list of { "title", "url", "snippet" }.
    """
    config.ensure_truth_config()
    query = claim.strip()
    if not query:
        return []

    # PII redaction before sending to external APIs
    try:
        from backend.services.fastino_client import redact_content_pii

        query = redact_content_pii(query)
    except Exception:
        pass

    return _search_claim_tavily(query, timeout=timeout)


def deep_research_claim(claim: str) -> dict[str, Any] | None:
    """
    Start deep research for a claim via Yutori Research API.
    Returns {task_id, view_url, status} immediately. Results in 5-10 min.
    """
    config.ensure_truth_config()
    if not config.is_yutori_enabled():
        return None

    from backend.services.yutori_client import deep_research_claim as yutori_deep_research

    return yutori_deep_research(claim)


def get_deep_research_result(task_id: str) -> dict[str, Any] | None:
    """
    Poll Yutori Research for task status and results.
    Returns {status, result, structured_result, citations, view_url}.
    """
    config.ensure_truth_config()
    if not config.is_yutori_enabled():
        return None

    from backend.services.yutori_client import get_deep_research_result as yutori_get_result

    return yutori_get_result(task_id)
