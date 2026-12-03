"""
Merch & sponsors API: /api/admin/promos* (admin token, like every /api/admin route).

The Setup page "Merch & sponsors" (admin/promos.js, <section id="tab-promos">) and the Live controls
card "Merch & sponsors" (#live-promo-card) call these. They drive core/promos.py PromoBoard
(core_state.promos, made by main.py) and broadcast {"type": "promo"} on /ws so /overlay/promo.html
follows at once.

Routes:
  GET  /api/admin/promos                 settings (the whole promos: block, cleaned) + pictures to pick
  PUT  /api/admin/promos                 save the promos: block (merged into config.yaml, other
                                         blocks untouched) and apply it at once
  GET  /api/admin/promos/live            the Live card: running promos, next up, counts, limits
  POST /api/admin/promos/show            {id, force?} put one on screen (409 + reason over a limit)
  POST /api/admin/promos/hide            take it off screen
  POST /api/admin/promos/chat            {id, force?} post its line in every chat (409 over a limit)
  POST /api/admin/promos/pause           {paused} rotation pause on / off
  POST /api/admin/promos/skip            the rotation passes over its next promo
  POST /api/admin/promos/preview         {item} show an unsaved promo on the overlay for show_sec
                                         (Setup page "Preview on overlay"; never counted, never posted)

Mounted by api/server.py next to the other admin routers. Also sends the FlaVR Bot companion a
fresh "promos" message after a save (core/companion_link.py).
"""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Header, HTTPException

from core.config import load_config, save_config
from core.local_guard import resolve_admin_token, token_matches
from core.promos import clean_item, read_settings

log = logging.getLogger("api.promos")


def create_promo_router(core_state, core_root) -> APIRouter:
    """Build the /api/admin/promos routes around ``core_state`` (api/server.py calls this once).
    ``core_root`` is the Stream Core folder (for data/admin_token.txt)."""
    router = APIRouter(prefix="/api/admin/promos", tags=["promos"])

    def _auth(token: Optional[str]) -> None:
        """401 unless ``token`` is the admin token (same rule as api/admin_routes.py _auth)."""
        expected = resolve_admin_token(core_state.config or {}, core_root)
        if not token_matches(token, expected):
            raise HTTPException(401, "Invalid or missing X-Admin-Token")

    def _board():
        """The PromoBoard, or 503 while Core is still starting."""
        board = getattr(core_state, "promos", None)
        if board is None:
            raise HTTPException(503, "Merch & sponsors not ready")
        return board

    def _pictures() -> list:
        """Stored pictures the page's Picture select offers (name + url)."""
        try:
            from core.media_library import default_library

            return [{"name": e["name"], "url": e["url"]} for e in default_library().list()
                    if e.get("kind") == "image"]
        except Exception:
            log.exception("stored files list failed")
            return []

    def _companion_push() -> None:
        """Tell the FlaVR Bot companion what runs now (its /merch and /sponsor)."""
        comp = getattr(core_state, "companion", None)
        board = getattr(core_state, "promos", None)
        if comp is not None and board is not None:
            try:
                comp.send("promos", board.companion_list())
            except Exception:
                log.exception("companion promos push failed")

    @router.get("")
    async def promos_get(x_admin_token: Optional[str] = Header(None)):
        """The settings as Core reads them (defaults filled in) and the pictures to pick from."""
        _auth(x_admin_token)
        board = _board()
        return {"settings": board.settings, "pictures": _pictures(), "today": board.today()}

    @router.put("")
    async def promos_put(body: Dict[str, Any] = Body(default={}), x_admin_token: Optional[str] = Header(None)):
        """Save the whole promos: block. Cleaned by core/promos.py read_settings first, so only
        known fields reach config.yaml and every sponsor keeps an ad label."""
        _auth(x_admin_token)
        board = _board()
        cfg = getattr(core_state, "config", None) or load_config()
        cleaned = read_settings({"promos": body})
        cfg["promos"] = cleaned
        core_state.config = cfg
        save_config(cfg)
        board.configure(cfg)
        await board.changed()
        _companion_push()
        log_ = getattr(core_state, "activity", None)
        if log_ is not None:
            log_.add("command", f"Merch & sponsors saved ({len(cleaned['items'])} promos)")
        return {"ok": True, "settings": board.settings}

    @router.get("/live")
    async def promos_live(x_admin_token: Optional[str] = Header(None)):
        """The Live controls card (polled every few seconds while Live controls shows)."""
        _auth(x_admin_token)
        return _board().live_card()

    @router.post("/show")
    async def promos_show(body: Dict[str, Any] = Body(default={}), x_admin_token: Optional[str] = Header(None)):
        """Put one promo on screen; 409 with the reason when a limit says no (the card then asks
        "Show anyway?" and sends ``force``)."""
        _auth(x_admin_token)
        board = _board()
        ok, why = board.show(str(body.get("id") or ""), by="Live card", force=bool(body.get("force")))
        if not ok:
            raise HTTPException(409, why)
        await board.changed()
        return {"ok": True, **board.live_card()}

    @router.post("/hide")
    async def promos_hide(x_admin_token: Optional[str] = Header(None)):
        """Take the promo off screen now."""
        _auth(x_admin_token)
        board = _board()
        board.hide()
        await board.changed()
        return {"ok": True, **board.live_card()}

    @router.post("/chat")
    async def promos_chat(body: Dict[str, Any] = Body(default={}), x_admin_token: Optional[str] = Header(None)):
        """Post one running promo's line in every chat; 409 with the reason over the chat limit."""
        _auth(x_admin_token)
        board = _board()
        item = board.find(str(body.get("id") or ""))
        if item is None or item not in board.running() or not board.enabled:
            raise HTTPException(404, "That promo isn't running today")
        ok, why = await board.post_chat(board.chat_text(item), force=bool(body.get("force")))
        if not ok:
            raise HTTPException(409, why)
        return {"ok": True, **board.live_card()}

    @router.post("/pause")
    async def promos_pause(body: Dict[str, Any] = Body(default={}), x_admin_token: Optional[str] = Header(None)):
        """Pause / resume the rotation (not saved: a Core restart resumes it)."""
        _auth(x_admin_token)
        board = _board()
        board.paused = bool(body.get("paused"))
        return {"ok": True, **board.live_card()}

    @router.post("/skip")
    async def promos_skip(x_admin_token: Optional[str] = Header(None)):
        """The rotation's next promo is passed over; its timer starts again."""
        _auth(x_admin_token)
        board = _board()
        board.skip()
        return {"ok": True, **board.live_card()}

    @router.post("/preview")
    async def promos_preview(body: Dict[str, Any] = Body(default={}), x_admin_token: Optional[str] = Header(None)):
        """Show a promo as typed (maybe unsaved) on the overlay for show_sec seconds, to check the
        look. Not counted toward the limits and never posted in chat."""
        _auth(x_admin_token)
        board = _board()
        src = body.get("item") if isinstance(body.get("item"), dict) else {}
        item = clean_item(src, item_id=str(src.get("id") or "preview"))
        if not item["name"]:
            raise HTTPException(400, "Give it a name first")
        shown = board.public(item)
        shown["show_id"] = -int(time.time())
        shown["shown_at"] = board.clock()
        shown["by"] = "preview"
        board.current = shown
        await board.changed()
        return {"ok": True}

    return router
