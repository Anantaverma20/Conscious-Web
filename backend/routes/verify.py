"""
POST /verify: News Truth – extract claims (Bem or Gemini), Fact Hunter search, Truth Judge, aggregate score.
"""
import logging
import os
from typing import Literal

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from backend import config
from backend.agents.truth.fact_hunter import deep_research_claim, get_deep_research_result, search_claim
from backend.agents.truth.judge import judge_claim
from backend.services.bem_client import extract_claims, flatten_and_filter_claims

logger = logging.getLogger(__name__)

router = APIRouter(tags=["verify"])


class VerifyRequest(BaseModel):
    url: str = Field("", description="Page URL for context or for Bem to fetch")
    content: str = Field("", description="Fallback page text when URL is not usable or for extraction")
    image_base64: str | None = Field(None, description="Optional screenshot for image-based fact-check")


class ClaimResult(BaseModel):
    claim: str
    verdict: Literal["True", "False", "Unverified"]
    confidence: int
    explanation: str
    source_url: str | None
    jury_unanimous: bool | None = None
    gemini_verdict: str | None = None
    reka_verdict: str | None = None


class VerifyResponse(BaseModel):
    page_trust_score: float = Field(..., description="0-100 aggregate trust score")
    claims: list[ClaimResult] = Field(default_factory=list)


def _compute_page_trust_score(claims: list[dict]) -> float:
    """Average confidence weighted by verdict: True contributes positively, False negatively, Unverified neutral."""
    if not claims:
        return 50.0
    total = 0.0
    for c in claims:
        conf = max(0, min(100, c.get("confidence", 0)))
        v = c.get("verdict", "Unverified")
        if v == "True":
            total += conf
        elif v == "False":
            total += 100 - conf  # invert: high confidence in False -> low trust
        else:
            total += 50  # Unverified counts as midpoint
    return round(total / len(claims), 1)


@router.post("/verify", response_model=VerifyResponse)
async def verify(request: VerifyRequest) -> VerifyResponse:
    """
    Fact-check the current page or screenshot: extract claims, search trusted sources, judge each claim.
    Returns page_trust_score (0-100) and per-claim verdicts with explanations and source links.
    """
    try:
        config.ensure_truth_config()
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=str(e))

    url = (request.url or "").strip()
    content = (request.content or "").strip()
    image_base64 = (request.image_base64 or "").strip() or None

    if not url and not content and not image_base64:
        raise HTTPException(status_code=400, detail="Provide at least one of: url, content, or image_base64.")

    # 1) Extract claims (Bem or Gemini from URL / content / image)
    try:
        items = extract_claims(
            url=url or None,
            content=content or None,
            image_base64=image_base64,
        )
    except Exception as e:
        logger.exception("Extraction failed")
        raise HTTPException(status_code=500, detail=f"Extraction failed: {e}")

    claim_strings = flatten_and_filter_claims(items)
    if not claim_strings:
        return VerifyResponse(
            page_trust_score=50.0,
            claims=[],
        )

    # 2) For each claim: Fact Hunter -> Truth Judge
    results: list[ClaimResult] = []
    for claim in claim_strings[:15]:
        try:
            evidence = search_claim(claim, timeout=10.0)
            judge_out = judge_claim(claim, evidence, timeout=12.0)
            results.append(
                ClaimResult(
                    claim=claim,
                    verdict=judge_out["verdict"],
                    confidence=judge_out["confidence"],
                    explanation=judge_out["explanation"],
                    source_url=judge_out.get("source_url"),
                    jury_unanimous=judge_out.get("jury_unanimous"),
                    gemini_verdict=judge_out.get("gemini_verdict"),
                    reka_verdict=judge_out.get("reka_verdict"),
                )
            )
        except Exception as e:
            logger.warning("Claim evaluation failed for %s: %s", claim[:50], e)
            results.append(
                ClaimResult(
                    claim=claim,
                    verdict="Unverified",
                    confidence=0,
                    explanation=f"Search or judge failed: {str(e)[:150]}",
                    source_url=None,
                    jury_unanimous=None,
                    gemini_verdict=None,
                    reka_verdict=None,
                )
            )

    # 3) Aggregate score and return
    score = _compute_page_trust_score([r.model_dump() for r in results])
    return VerifyResponse(page_trust_score=score, claims=results)


class DeepResearchRequest(BaseModel):
    claim: str = Field(..., description="Factual claim to research deeply")


@router.get("/health/truth")
async def health_truth():
    """
    Diagnostic: which Truth services are configured (no keys exposed).
    Call ensure_truth_config first so values are fresh. Helps debug 503 "Yutori not configured".
    """
    try:
        config.ensure_truth_config()
    except RuntimeError:
        pass  # Return status even if required keys missing
    return {
        "yutori_enabled": config.is_yutori_enabled(),
        "tavily_enabled": bool(config.TAVILY_API_KEY),
        "reka_enabled": config.is_reka_enabled(),
        "reka_vision_enabled": config.is_reka_enabled(),  # video fact-check uses same key
        "fastino_enabled": config.is_fastino_enabled(),
        "yutori_key_in_env": bool(os.getenv("YUTORI_API_KEY", "").strip()),
    }


@router.get("/health/fastino")
async def health_fastino():
    """
    Test Fastino PII API connectivity. Runs a minimal redaction request.
    Use this to verify the API key and endpoint work (checks "LAST USED" on Fastino dashboard).
    """
    if not os.getenv("FASTINO_API_KEY", "").strip():
        return {"ok": False, "message": "FASTINO_API_KEY not set in .env"}
    try:
        from backend.services.fastino_client import redact_pii_with_debug

        test_text = "Contact Jamie Smith at jamie@example.com"
        result, debug = redact_pii_with_debug(test_text)
        # Success: PII should be redacted (e.g. <FULL_NAME>, <EMAIL_ADDRESS>)
        if result != test_text and ("<" in result or ">" in result):
            return {"ok": True, "message": "Fastino PII API responding", "sample_output": result[:80]}
        if result == test_text:
            return {
                "ok": False,
                "message": "Fastino returned original text (API error or wrong model_id)",
                "debug": debug,
            }
        return {"ok": True, "message": "Fastino responded", "sample_output": result[:80]}
    except Exception as e:
        return {"ok": False, "message": str(e)[:200]}


@router.post("/verify/deep-research")
async def start_deep_research(request: DeepResearchRequest):
    """
    Start a deep research task for a claim via Yutori Research API.
    Returns task_id and view_url immediately. Poll GET /verify/deep-research/{task_id} for results (5-10 min).
    """
    try:
        config.ensure_truth_config()
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=str(e))

    # Check both os.getenv and config (config is lazy-loaded; os.getenv is authoritative for .env)
    yutori_key = os.getenv("YUTORI_API_KEY", "").strip() or (config.YUTORI_API_KEY or "")
    if not yutori_key:
        logger.warning(
            "[deep-research] Yutori not configured: YUTORI_API_KEY missing. "
            "Restart backend after adding YUTORI_API_KEY to .env"
        )
        raise HTTPException(status_code=503, detail="Yutori API not configured. Set YUTORI_API_KEY for deep research.")

    claim = (request.claim or "").strip()
    if not claim:
        raise HTTPException(status_code=400, detail="Claim is required.")

    result = deep_research_claim(claim)
    if not result:
        raise HTTPException(
            status_code=500,
            detail="Failed to start deep research task. Check backend logs. Yutori Research may be slow—try again or check api.yutori.com.",
        )

    return {
        "task_id": result.get("task_id", ""),
        "view_url": result.get("view_url", ""),
        "status": result.get("status", "queued"),
    }


@router.get("/verify/deep-research/{task_id}")
async def poll_deep_research(task_id: str):
    """
    Poll Yutori Research for task status and results.
    Returns {status, result, structured_result, citations, view_url} when succeeded.
    """
    try:
        config.ensure_truth_config()
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=str(e))

    yutori_key = os.getenv("YUTORI_API_KEY", "").strip() or (config.YUTORI_API_KEY or "")
    if not yutori_key:
        raise HTTPException(status_code=503, detail="Yutori API not configured.")

    result = get_deep_research_result(task_id)
    if not result:
        raise HTTPException(status_code=404, detail="Task not found or error fetching status.")

    return result
