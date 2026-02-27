"""
Scout routes: Watch pages via Yutori Scouting API.
Create scouts, list, get updates, delete. Webhook receiver for Composio notifications.
"""
import asyncio
import logging
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from backend import config

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/scout", tags=["scout"])

# In-memory store of scout_id -> {url, query, entity_id} for webhook context
_scout_meta: dict[str, dict[str, Any]] = {}


class ScoutCreateRequest(BaseModel):
    url: str = Field("", description="Page URL being watched")
    query: str = Field(..., description="What to monitor (e.g. 'alert when article updated')")
    interval_seconds: int = Field(86400, description="Check interval in seconds (min 1800)")
    webhook_base_url: str | None = Field(None, description="Base URL for webhook (e.g. https://your-ngrok.ngrok.io)")
    entity_id: str | None = Field(None, description="Composio entity ID for email notifications")


@router.post("")
async def create_scout(request: ScoutCreateRequest):
    """
    Create a Yutori scout to monitor a page. Optionally configure webhook for Composio email notifications.
    """
    try:
        config.ensure_scout_config()
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=str(e))

    query = (request.query or "").strip()
    if not query:
        raise HTTPException(status_code=400, detail="Query is required.")

    webhook_url = None
    if request.webhook_base_url:
        webhook_url = request.webhook_base_url.rstrip("/") + "/scout/webhook"

    from backend.services.yutori_client import create_scout as yutori_create_scout

    result = yutori_create_scout(
        query=f"Monitor: {query}. URL context: {request.url or 'N/A'}.",
        interval_seconds=max(1800, request.interval_seconds),
        webhook_url=webhook_url,
    )

    if not result:
        raise HTTPException(status_code=500, detail="Failed to create scout.")

    scout_id = result.get("id", "")
    if scout_id:
        _scout_meta[scout_id] = {
            "url": request.url,
            "query": query,
            "entity_id": request.entity_id or config.get_composio_entity_id(),
        }

    return result


@router.get("/list")
async def list_scouts():
    """List active scouts for the API key."""
    try:
        config.ensure_scout_config()
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=str(e))

    from backend.services.yutori_client import list_scouts as yutori_list_scouts

    scouts = yutori_list_scouts()
    return {"scouts": scouts, "total": len(scouts)}


@router.get("/{scout_id}/updates")
async def get_scout_updates(scout_id: str, page_size: int = 20, cursor: str | None = None):
    """Get updates for a scout."""
    try:
        config.ensure_scout_config()
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=str(e))

    from backend.services.yutori_client import get_scout_updates as yutori_get_updates

    result = yutori_get_updates(scout_id, page_size=page_size, cursor=cursor)
    if not result:
        raise HTTPException(status_code=404, detail="Scout not found or error fetching updates.")
    return result


@router.delete("/{scout_id}")
async def delete_scout(scout_id: str):
    """Mark scout as done (archive) and stop monitoring."""
    try:
        config.ensure_scout_config()
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=str(e))

    from backend.services.yutori_client import delete_scout as yutori_delete_scout

    ok = yutori_delete_scout(scout_id)
    if scout_id in _scout_meta:
        del _scout_meta[scout_id]
    if not ok:
        raise HTTPException(status_code=500, detail="Failed to mark scout as done.")
    return {"ok": True, "scout_id": scout_id}


@router.post("/webhook")
async def scout_webhook(payload: dict[str, Any]):
    """
    Receive Yutori scout webhook. On update, send email via Composio if configured.
    Yutori calls this when a scout produces new results.
    """
    if not config.is_composio_enabled():
        logger.info("[scout] Webhook received but Composio not configured, skipping notification")
        return {"ok": True}

    scout_id = payload.get("scout_id") or payload.get("id") or ""
    meta = _scout_meta.get(scout_id, {})
    entity_id = meta.get("entity_id") or config.get_composio_entity_id()
    if not entity_id:
        logger.warning("[scout] Webhook received but no entity_id for email")
        return {"ok": True}

    # Extract summary from webhook payload
    updates = payload.get("updates", [])
    content_parts = []
    for u in updates if isinstance(updates, list) else []:
        if isinstance(u, dict):
            content_parts.append(u.get("content", "") or str(u)[:500])
    summary = "\n\n".join(content_parts)[:3000] if content_parts else str(payload)[:2000]

    query = meta.get("query", "") or payload.get("query", "Scout update")
    subject = f"Conscious Web Scout: {query[:60]}"

    try:
        from backend.services.composio_bridge import run_connector_step

        result = await asyncio.to_thread(
            run_connector_step,
            entity_id=entity_id,
            user_command=f"Send an email with subject '{subject}' and body: {summary}. This is a scout update notification.",
            task_spec=f"Send email. Subject: {subject}. Body: {summary}",
            page_context="",
            url=meta.get("url", ""),
        )
        if result.get("error"):
            logger.warning("[scout] Composio email failed: %s", result["error"])
        else:
            logger.info("[scout] Notification email sent via Composio")
    except Exception as e:
        logger.exception("[scout] Webhook Composio notification failed: %s", e)

    return {"ok": True}
