"""
Truth Judge: given a claim and evidence snippets, return verdict (True/False/Unverified),
confidence 0-100, explanation, and best source_url.
Multi-model jury: Gemini + Reka when REKA_API_KEY is set.
"""
import json
import logging
import os
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Literal

from backend import config

logger = logging.getLogger(__name__)

Verdict = Literal["True", "False", "Unverified"]
VALID_VERDICTS = ("True", "False", "Unverified")


def _parse_judge_response(raw: str, best_url: str | None) -> dict[str, Any] | None:
    """Parse JSON response from judge model. Returns dict or None on parse error."""
    if not raw:
        return None
    raw = raw.strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```\w*\n?", "", raw)
        raw = re.sub(r"\n?```\s*$", "", raw)
    try:
        data = json.loads(raw)
        verdict = data.get("verdict") or "Unverified"
        if verdict not in VALID_VERDICTS:
            verdict = "Unverified"
        confidence = data.get("confidence")
        if not isinstance(confidence, (int, float)):
            confidence = 0
        confidence = max(0, min(100, int(confidence)))
        explanation = (data.get("explanation") or "").strip() or "No explanation."
        source_url = data.get("source_url") if data.get("source_url") else best_url
        return {
            "verdict": verdict,
            "confidence": confidence,
            "explanation": explanation,
            "source_url": source_url,
        }
    except Exception:
        return None


def _judge_with_gemini(prompt: str, best_url: str | None) -> dict[str, Any] | None:
    """Run Gemini judge. Returns verdict dict or None on failure."""
    api_key = os.environ.get("GOOGLE_API_KEY") or getattr(config, "GOOGLE_API_KEY", None) or ""
    if not api_key:
        return None
    try:
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=api_key)
        response = client.models.generate_content(
            model="gemini-2.0-flash",
            contents=prompt,
            config=types.GenerateContentConfig(
                temperature=0.2,
                response_mime_type="application/json",
            ),
        )
        if not response or not response.text:
            return None
        return _parse_judge_response(response.text, best_url)
    except Exception as e:
        logger.warning("Gemini Judge failed: %s", e)
        return None


def _judge_with_reka(prompt: str, best_url: str | None) -> dict[str, Any] | None:
    """Run Reka Core judge. Returns verdict dict or None on failure."""
    api_key = os.environ.get("REKA_API_KEY") or getattr(config, "REKA_API_KEY", None) or ""
    if not api_key:
        return None
    try:
        from reka.client import Reka

        client = Reka(api_key=api_key)
        response = client.chat.create(
            model="reka-core",
            messages=[{"role": "user", "content": prompt}],
        )
        if not response or not getattr(response, "responses", None) or not response.responses:
            return None
        content = response.responses[0].message.content if hasattr(response.responses[0].message, "content") else ""
        if not content:
            return None
        return _parse_judge_response(content, best_url)
    except Exception as e:
        logger.warning("Reka Judge failed: %s", e)
        return None


def judge_claim(
    claim: str,
    evidence: list[dict[str, Any]],
    *,
    timeout: float = 15.0,
) -> dict[str, Any]:
    """
    Evaluate whether evidence supports, contradicts, or is insufficient for the claim.
    When REKA_API_KEY is set, runs Gemini + Reka in parallel (jury system).
    Returns: { verdict, confidence, explanation, source_url, jury_unanimous?, gemini_verdict?, reka_verdict? }
    """
    config.ensure_truth_config()
    api_key = os.environ.get("GOOGLE_API_KEY") or getattr(config, "GOOGLE_API_KEY", None) or ""
    if not api_key:
        return {
            "verdict": "Unverified",
            "confidence": 0,
            "explanation": "Missing API key for Truth Judge.",
            "source_url": None,
        }

    evidence_text = ""
    best_url: str | None = None
    for i, e in enumerate(evidence[:10]):
        title = e.get("title") or ""
        url = e.get("url") or ""
        snippet = e.get("snippet") or e.get("content") or ""
        if url and best_url is None:
            best_url = url
        evidence_text += f"[Source {i + 1}] {title}\nURL: {url}\n{snippet}\n\n"

    if not evidence_text.strip():
        evidence_text = "(No evidence from trusted sources found.)"

    # PII redaction before sending to external APIs
    try:
        from backend.services.fastino_client import redact_content_pii

        claim = redact_content_pii(claim)
        evidence_text = redact_content_pii(evidence_text)
    except Exception:
        pass

    prompt = f"""You are a fact-checker. Evaluate whether the EVIDENCE supports, contradicts, or is insufficient to verify the CLAIM.

CLAIM: {claim}

EVIDENCE from trusted news/fact-check sources:
{evidence_text[:8000]}

Respond with a JSON object with exactly these keys:
- "verdict": one of "True", "False", "Unverified"
  - "True" = evidence from trusted sources supports the claim
  - "False" = evidence contradicts or debunks the claim
  - "Unverified" = evidence is missing or insufficient to decide
- "confidence": number 0-100 (how confident you are in the verdict)
- "explanation": one sentence citing the source (e.g. "Refuted by AP News: actual revenue was lower.")
- "source_url": the URL of the best supporting or refuting article, or null if Unverified

Output ONLY valid JSON, no markdown or other text."""

    use_reka = config.is_reka_enabled()
    gemini_result: dict[str, Any] | None = None
    reka_result: dict[str, Any] | None = None

    if use_reka:
        with ThreadPoolExecutor(max_workers=2) as ex:
            f_gemini = ex.submit(_judge_with_gemini, prompt, best_url)
            f_reka = ex.submit(_judge_with_reka, prompt, best_url)
            try:
                gemini_result = f_gemini.result(timeout=timeout)
            except Exception as e:
                logger.warning("Gemini Judge timeout/error: %s", e)
            try:
                reka_result = f_reka.result(timeout=timeout)
            except Exception as e:
                logger.warning("Reka Judge timeout/error: %s", e)
    else:
        gemini_result = _judge_with_gemini(prompt, best_url)

    # Aggregate jury verdict
    base = {
        "verdict": "Unverified",
        "confidence": 0,
        "explanation": "No response from Judge model.",
        "source_url": best_url,
    }

    if gemini_result and reka_result:
        # Both succeeded: jury logic
        gv, rv = gemini_result["verdict"], reka_result["verdict"]
        gc, rc = gemini_result["confidence"], reka_result["confidence"]
        if gv == rv:
            base["verdict"] = gv
            base["confidence"] = (gc + rc) // 2
            base["explanation"] = gemini_result["explanation"]
            base["source_url"] = gemini_result.get("source_url") or best_url
            base["jury_unanimous"] = True
            base["gemini_verdict"] = gv
            base["reka_verdict"] = rv
        else:
            # Disagree: use higher confidence, reduce by 20%
            if gc >= rc:
                base["verdict"] = gv
                base["confidence"] = max(0, int(gc * 0.8))
                base["explanation"] = f"Gemini: {gemini_result['explanation']} | Reka: {reka_result['explanation']}"
            else:
                base["verdict"] = rv
                base["confidence"] = max(0, int(rc * 0.8))
                base["explanation"] = f"Reka: {reka_result['explanation']} | Gemini: {gemini_result['explanation']}"
            base["source_url"] = gemini_result.get("source_url") or reka_result.get("source_url") or best_url
            base["jury_unanimous"] = False
            base["gemini_verdict"] = gv
            base["reka_verdict"] = rv
    elif gemini_result:
        base.update(gemini_result)
        base["jury_unanimous"] = None  # single model
    elif reka_result:
        base.update(reka_result)
        base["jury_unanimous"] = None
    else:
        base["explanation"] = "Judge error: both models failed."

    return base
