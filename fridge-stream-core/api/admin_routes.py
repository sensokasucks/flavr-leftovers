"""
Admin API for users, points, account linking, chat history export,
and the hybrid config / commands editor.

Protected by a simple shared token from config (points.admin_token).

Every route lives under /api/admin and checks the ``X-Admin-Token`` header (``_auth``),
which admin/admin.js sends on each call. ``create_admin_router`` is mounted by
api/server.py; routes reach the running Core through ``core_state`` (CoreState,
filled by main.py's StreamCore).

Config saves: each page saves only its own block of config.yaml, starting from the whole
live (or on-disk) config, so the other blocks (command_groups, plugin / market settings,
reactions ...) are kept. ``save_config`` writes exactly what it is given, so never call it
with a partial dict.

Map of the sections below (in order): stats / users / chat, Paid list, config + commands
editor, platforms, Twitch sign-in, command groups, reactions, chat games, alerts, avatars,
red flags, chat overlay style, overlay assets, stored files, chat widgets, integrations
test bench, credits, game plugins.
"""

from __future__ import annotations

import copy
import logging
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Body, Header, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from core.config import (
    DEFAULTS,
    config_file_info,
    load_commands,
    load_config,
    save_commands,
    save_config,
)
from core import plugin_manifest
from core.command_groups import catalog_status
from core.config_secrets import hide_secrets, keep_secrets
from core.dashboard_signin import mark_signed_in, sign_in_here_problem
from core.local_guard import is_placeholder_token, resolve_admin_token, token_matches
from core.models import ChatEvent, ChatUser, Platform
from core.store import NAME_ID_PREFIX
from core.alerts import (
    SKINS,
    build_alert,
    kind_catalog,
    read_alert_settings,
    read_custom_css,
    write_alert_settings,
    write_custom_css,
)

log = logging.getLogger("api.admin")

# the fridge-stream-core folder (data/, config/ live under it)
_CORE_ROOT = Path(__file__).resolve().parent.parent

# Stream Rooms text settings that list Stored files pictures by name, comma-separated: key -> what
# Stored files' "Used by" calls it. Keep in step with MEDIA_PICKS in admin/rooms-setup.js.
ROOMS_PICTURE_KEYS = {"r22_bb_core": "Route 22 billboards", "r81_bb_core": "Route 81 billboards"}

# Request bodies (pydantic models). FastAPI answers 422 on its own when a body doesn't fit.


class PointsBody(BaseModel):
    """POST /users/{id}/points: add (or with a negative delta, take) points."""

    delta: int
    reason: str = "admin adjust"


class LinkBody(BaseModel):
    """POST /users/{id}/link: attach another platform account to this person."""

    platform: str
    platform_user_id: str = ""          # empty: link by ``username`` instead
    username: str = ""
    display_name: str = ""


class MergeBody(BaseModel):
    """POST /users/{id}/merge: fold another user (and their points) into this one."""

    absorb_user_id: int = Field(..., description="User id to merge INTO the path user")


class ClearChatBody(BaseModel):
    """Chat history → Clear history…: ``filtered`` = only lines the page's filters match."""
    older_than_days: float = Field(0, ge=0, le=36500)   # 0 = any age
    keep_flagged: bool = True                            # never delete red-flagged chatters' lines
    filtered: bool = False
    user_id: Optional[int] = None
    platform: str = ""
    q: str = ""
    flagged: bool = False
    flag: str = ""
    dry_run: bool = False                                # only count


class NotesBody(BaseModel):
    notes: str = ""


class YouTubeVideoBody(BaseModel):
    video: str = ""


class ConfigSaveBody(BaseModel):
    """Full config dict as edited by the GUI. Written to config.yaml.

    ``clear_secrets``: dotted paths of saved secrets to remove (the Settings form's "Remove the
    saved one" boxes). Any other secret that comes back empty keeps its saved value
    (core/config_secrets.keep_secrets), because GET /config never sends secrets.
    """

    config: Dict[str, Any]
    clear_secrets: List[str] = []


class CommandsSaveBody(BaseModel):
    """Full commands map as edited by the GUI. Written to commands.json."""

    commands: Dict[str, Any]


class CommandGroupsSaveBody(BaseModel):
    """Replace the command_groups section of config.yaml and hot-apply."""

    groups: Dict[str, Any]


class AlertTestBody(BaseModel):
    """Fire a test (or live-shaped) alert on the overlay."""

    kind: str = "follow"
    username: str = "TestViewer"
    display_name: str = ""
    platform: str = "kick"
    amount: Optional[float] = None
    currency: str = ""
    months: Optional[int] = None
    qty: Optional[int] = None
    viewers: Optional[int] = None
    message: str = ""
    duration_ms: Optional[int] = None
    item: str = ""            # a YouTube gift's / Super Sticker's name
    # also read it aloud through text-to-speech (the Alerts test's "Read aloud" tick, core/tts.py
    # TtsEngine.on_alert); needs TTS on, works even when that alert's trigger is off
    read_aloud: bool = False


class AlertStyleBody(BaseModel):
    """Skin + optional custom CSS (+ options such as sound_volume) for the alerts overlay (no Core restart)."""

    skin: Optional[str] = None
    css: Optional[str] = None
    options: Optional[Dict[str, Any]] = None
    # which saved stylesheet `css` goes to: "" / "default" = the main one, else a named slot (?css=<slot>)
    slot: Optional[str] = None


class ChatStyleBody(BaseModel):
    """Skin, custom CSS and behaviour options for the chat overlay (no Core restart)."""

    skin: Optional[str] = None
    css: Optional[str] = None
    options: Optional[Dict[str, Any]] = None
    # which saved stylesheet `css` goes to: "" / "default" = the main one, else a named slot (?css=<slot>)
    slot: Optional[str] = None


class CommandTestBody(BaseModel):
    """Simulate a chat command through the real router (admin Integrations tab)."""

    message: str = Field(..., description="Full chat text, e.g. !spawn creeper 2")
    username: str = "TestAdmin"
    display_name: str = ""
    platform: str = "kick"
    is_mod: bool = False
    is_admin: bool = True
    is_subscriber: bool = False
    dry_run: bool = True


class MetricsTestBody(BaseModel):
    """Push synthetic metrics to game integrations + overlays."""

    viewers: int = 42
    cpm: float = 5.0
    command_rate: float = 1.0
    power_level: int = Field(8, ge=0, le=15)


class CreditsPlayBody(BaseModel):
    """POST /credits/play: roll / stop / freeze the end credits (None = leave as is)."""

    playing: Optional[bool] = None
    mode: Optional[str] = None
    freeze: Optional[bool] = None
    restart: bool = False


class CreditsSeedBody(BaseModel):
    """POST /credits/seed: add a name to the credits by hand (testing, or someone chat missed)."""

    username: str
    display_name: str = ""
    platform: str = "twitch"
    is_mod: bool = False
    message: str = "(seed)"


class CreditsEnableBody(BaseModel):
    enabled: bool


# coerce_plugin_field returns this for "leave the saved value as it is" (an empty number box)
_SKIP = object()


def coerce_plugin_field(field: dict, raw: Any) -> Any:
    """A dashboard value -> what goes in config.yaml, by the manifest field type."""
    kind = str(field.get("type") or "text")
    if kind == "checkbox":
        return bool(raw)
    if kind == "number":
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            return None if field.get("nullable") else _SKIP
        try:
            num = float(raw)
        except (TypeError, ValueError):
            raise ValueError("needs a number")
        if "min" in field and num < float(field["min"]):
            raise ValueError(f"must be at least {field['min']}")
        return int(num) if num.is_integer() and float(field.get("step") or 1) >= 1 else num
    if kind in ("list", "lines"):
        if isinstance(raw, str):
            sep = "\n" if kind == "lines" else None
            parts = raw.split("\n") if sep else raw.replace("\n", ",").split(",")
        else:
            parts = list(raw or [])
        out = [str(x).strip() for x in parts if str(x).strip()]
        return [x.upper() for x in out] if field.get("upper") else out
    if kind == "map":
        if isinstance(raw, dict):
            items = list(raw.items())
        else:
            items = []
            for line in str(raw or "").replace(",", "\n").split("\n"):
                line = line.strip()
                if not line:
                    continue
                sep = "=" if "=" in line else ":"
                if sep not in line:
                    continue
                key, val = line.rsplit(sep, 1)      # keys may hold ':' (minecraft:diamond:2)
                items.append((key.strip(), val.strip()))
        out = {}
        for key, val in items:
            try:
                out[str(key)] = float(val)
            except (TypeError, ValueError):
                continue
        return out
    text = "" if raw is None else str(raw)
    if kind != "password":
        text = text.strip()
    if field.get("upper"):
        text = text.upper()
    if kind == "select" and field.get("options") and text not in [str(o) for o in field["options"]]:
        raise ValueError("not one of the choices")
    return text


def _get_path(data: dict, key: str) -> Any:
    """``data["a"]["b"]`` for key "a.b", or None when a part is missing."""
    cur: Any = data
    for part in key.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return cur


def _set_path(data: dict, key: str, value: Any) -> None:
    """Set ``data["a"]["b"] = value`` for key "a.b", creating the dicts in between."""
    parts = key.split(".")
    cur = data
    for part in parts[:-1]:
        nxt = cur.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[part] = nxt
        cur = nxt
    cur[parts[-1]] = value


def _core_base(cfg: dict) -> str:
    """Core's own address from config (``core.host`` / ``core.port``), for overlay links."""
    core = cfg.get("core") or {}
    return f"http://{core.get('host', '127.0.0.1')}:{int(core.get('port', 3850))}"


def clean_platform_fields(cfg: dict) -> None:
    """Pasted links → the channel name / video id each adapter needs (saved that way)."""
    from core.platform_links import kick_slug, twitch_channel, youtube_video_id

    for plat, key, fn in (("kick", "channel_slug", kick_slug), ("twitch", "channel", twitch_channel),
                          ("youtube", "video_id", youtube_video_id)):
        section = cfg.get(plat)
        if not isinstance(section, dict) or not section.get(key):
            continue
        raw = str(section[key])
        clean = fn(raw)
        if clean and clean != raw:
            cfg[plat] = {**section, key: clean}


def restart_info(core_state) -> list:
    """What changed since Core started that only a restart applies (shown after a save)."""
    from core.restart import restart_needed

    boot = getattr(core_state, "boot_config", None)
    if not isinstance(boot, dict):
        return []
    return restart_needed(boot, getattr(core_state, "config", None) or {}, plugin_manifest.installed())


def _can_restart_raw():
    from core.restart import can_restart

    return can_restart()


def _can_restart() -> bool:
    """Can the dashboard's Restart button bring Core back by itself (core/restart.py)?"""
    return _can_restart_raw()[0]


def keep_admin_token(incoming: dict, live: dict) -> None:
    """Swap an empty / placeholder points.admin_token in a config save for the live one."""
    current = ((live or {}).get("points") or {}).get("admin_token")
    pts = incoming.get("points")
    if not isinstance(pts, dict):
        if isinstance((live or {}).get("points"), dict):
            incoming["points"] = copy.deepcopy(live["points"])
        return
    if is_placeholder_token(pts.get("admin_token")):
        pts = dict(pts)
        if current is None:
            pts.pop("admin_token", None)
        else:
            pts["admin_token"] = current
        incoming["points"] = pts


def create_admin_router(core_state) -> APIRouter:
    """Build every /api/admin route around ``core_state``. Called once by api/server.py."""
    router = APIRouter(prefix="/api/admin", tags=["admin"])

    # Small getters: each raises 503 while that part of Core isn't ready yet.
    def _store():
        store = getattr(core_state, "store", None)
        if not store:
            raise HTTPException(503, "Store not ready")
        return store

    def _plugin_rows(cfg: dict, base: str) -> list:
        """One row per installed plugin (core/plugins.py PluginManager.info), [] without plugins."""
        mgr = getattr(core_state, "plugins", None)
        return mgr.info(cfg, base) if mgr is not None else []

    def _plugins_follow(cfg: dict) -> None:
        """Hand a saved config to the running plugins (they apply what they can live)."""
        mgr = getattr(core_state, "plugins", None)
        if mgr is not None:
            mgr.apply_config(cfg)

    def _auth(token: Optional[str]):
        """Raise 401 unless ``token`` is the admin token. Every route calls this first."""
        # Placeholder tokens ("change-me") are never accepted; Core falls back
        # to the random token it generated in data/admin_token.txt.
        expected = resolve_admin_token(core_state.config or {}, _CORE_ROOT)
        if not token_matches(token, expected):
            raise HTTPException(
                401,
                "Not signed in (admin token missing or wrong). Press \"Sign in on this PC\", or double-click "
                "\"Open Stream Core dashboard\" next to START Stream Core.bat (the token itself is "
                "points.admin_token in config.yaml, or data/admin_token.txt).",
            )
        # the dashboard works on this PC now: Core stops opening it at every start
        # (core/dashboard_signin.should_open_at_start; core.open_dashboard still can)
        mark_signed_in(_CORE_ROOT)

    @router.post("/sign-in-here")
    async def sign_in_here(request: Request):
        """The token box's "Sign in on this PC" button (admin.js signInHere): hands the admin token
        to Core's own dashboard page on this PC, nothing else. No token needed, by design; the
        checks are core/dashboard_signin.sign_in_here_problem (checklists/admin-hub.md). The phone
        door never passes it on (not on api/phone_server.py ALLOWED)."""
        client = request.client.host if request.client else ""
        why = sign_in_here_problem(client, request.headers)
        if why:
            raise HTTPException(403, why)
        token = resolve_admin_token(core_state.config or {}, _CORE_ROOT)
        if not token:
            raise HTTPException(503, "Stream Core has no admin token yet. See the black Stream Core window.")
        return {"token": token}

    # ------------------------------------------------------------------
    # Existing: stats / users / chat
    # ------------------------------------------------------------------

    @router.get("/stats")
    async def stats(x_admin_token: Optional[str] = Header(None)):
        """Database totals: users, saved chat messages, points handed out."""
        _auth(x_admin_token)
        return await _store().stats()

    @router.get("/activity")
    async def activity(after: int = 0, limit: int = 100, x_admin_token: Optional[str] = Header(None)):
        """Stream events feed for the Live page window (core/activity.py): lines with id > ``after``,
        oldest first, plus ``last`` (pass it back as ``after`` next time). Empty until Core has started."""
        _auth(x_admin_token)
        log = getattr(core_state, "activity", None)
        if log is None:
            return {"items": [], "last": 0}
        return log.since(after, limit)

    @router.get("/status")
    async def runtime_status(x_admin_token: Optional[str] = Header(None)):
        """
        Hub status: which adapters/games are running, metrics snapshot,
        active command groups, and overlay / related tool URLs.
        """
        _auth(x_admin_token)
        cfg = getattr(core_state, "config", None) or load_config()
        metrics = {}
        if core_state.metrics:
            snap = core_state.metrics.snapshot()
            metrics = {
                "viewers": snap.viewers,
                "viewers_by_platform": getattr(snap, "viewers_by_platform", {}),
                "cpm": snap.cpm,
                "power_level": snap.power_level,
                "command_rate": snap.command_rate,
            }

        adapters_live = list((core_state.adapters or {}).keys())
        games_live = list((core_state.games or {}).keys())
        router = core_state.router
        groups = sorted(router.enabled_groups) if router else ["core"]

        # Config intent vs live
        platforms = {}
        core = getattr(core_state, "core", None)
        for key in ("kick", "twitch", "youtube"):
            section = cfg.get(key) or {}
            info = core.platform_info(key) if core is not None and hasattr(core, "platform_info") else {}
            running = key in adapters_live
            state = info.get("state") or ("connected" if running else "stopped")
            platforms[key] = {
                "configured_enabled": bool(section.get("enabled")),
                # "running" = the adapter is up and not stuck retrying
                "running": running and state != "retrying",
                "state": state if running else "stopped",
                "connected": bool(info.get("connected")) if running else False,
                "last_error": str(info.get("last_error") or ""),
                "last_message_at": info.get("last_message_at"),
                "detail": section.get("channel_slug")
                or section.get("channel")
                or section.get("video_id")
                or "",
            }
        port = int((cfg.get("core") or {}).get("port", 3850))
        host = (cfg.get("core") or {}).get("host", "127.0.0.1")
        base = f"http://{host}:{port}"

        # Game plugins: config intent vs live (plugins/<id>/; none installed = empty)
        plugin_rows = _plugin_rows(cfg, base)
        games_cfg = {
            row["id"]: {
                "name": row["name"],
                "configured_enabled": row["configured_enabled"],
                "running": row["running"],
                "player_name": str(row["values"].get("player_name") or ""),
                "bridge_url": str(row["status"].get("bridge_url") or row["values"].get("bridge_url") or ""),
                "detail": str(row["status"].get("detail") or ""),
                "error": row["error"] or str(row["status"].get("error") or ""),
            }
            for row in plugin_rows
        }

        from core.overlay_catalog import sources as overlay_sources

        sources = overlay_sources(base)
        # Each installed game plugin's overlays (its own pages on 3850 + its bridge's pages)
        for row in plugin_rows:
            for o in row["overlays"]:
                name = str(o.get("name") or "")
                if not name.lower().startswith(str(row["name"]).lower()):
                    name = f'{row["name"]}: {name}'
                sources.append({**o, "name": name, "plugin": row["id"]})

        cmd_count = 0
        if router:
            cmd_count = len({c.name for c in router.commands.values() if c.enabled})

        return {
            "ok": True,
            "core": {
                "host": host,
                "port": port,
                "command_prefix": (cfg.get("core") or {}).get("command_prefix", "!"),
            },
            "platforms": platforms,
            "games": games_cfg,
            "adapters_running": adapters_live,
            "games_running": games_live,
            "command_groups_active": groups,
            "commands_loaded": cmd_count,
            "points_enabled": bool((cfg.get("points") or {}).get("enabled", False)),
            "chat_log_enabled": bool((cfg.get("chat_log") or {}).get("enabled", False)),
            "chat_log_only_flagged": bool((cfg.get("chat_log") or {}).get("only_flagged", False)),
            "chat_log_keep_days": (cfg.get("chat_log") or {}).get("keep_days", 0) or 0,
            "credits": {
                "configured_enabled": bool((cfg.get("credits") or {}).get("enabled")),
                "running": bool(getattr(getattr(core_state, "credits", None), "enabled", False)),
                "count": len(getattr(getattr(core_state, "credits", None), "chatters", {}) or {}),
            },
            "reactions": (
                core_state.reactions.status() if getattr(core_state, "reactions", None) else {"enabled": False}
            ),
            "chat_games": (
                {k: v for k, v in core_state.chat_games.status().items() if k in ("enabled", "active", "boards", "stats")}
                if getattr(core_state, "chat_games", None) else {"enabled": False}
            ),
            "metrics": metrics,
            "sources": sources,
            "server_time": time.time(),
            "restart_needed": restart_info(core_state),
            "can_restart": _can_restart(),
        }

    @router.get("/users")
    async def list_users(
        q: str = "",
        limit: int = Query(100, ge=1, le=500),
        offset: int = Query(0, ge=0),
        x_admin_token: Optional[str] = Header(None),
    ):
        _auth(x_admin_token)
        return await _store().list_users(q=q, limit=limit, offset=offset)

    @router.get("/users/{user_id}")
    async def get_user(user_id: int, x_admin_token: Optional[str] = Header(None)):
        _auth(x_admin_token)
        u = await _store().get_user(user_id)
        if not u:
            raise HTTPException(404, "User not found")
        return u

    @router.post("/users/{user_id}/points")
    async def adjust_points(
        user_id: int,
        body: PointsBody,
        x_admin_token: Optional[str] = Header(None),
    ):
        _auth(x_admin_token)
        if not await _store().get_user(user_id):
            raise HTTPException(404, "User not found")
        return await _store().adjust_points(user_id, body.delta, body.reason, "admin")

    @router.post("/users/{user_id}/link")
    async def link_identity(
        user_id: int,
        body: LinkBody,
        x_admin_token: Optional[str] = Header(None),
    ):
        _auth(x_admin_token)
        if not await _store().get_user(user_id):
            raise HTTPException(404, "User not found")
        platform = body.platform.lower().strip()
        if platform not in ("kick", "twitch", "youtube"):
            raise HTTPException(400, "platform must be kick, twitch or youtube")
        pid = body.platform_user_id.strip()
        username = body.username.strip().lstrip("@")
        if not pid:
            # By name: the account Core already knows by that name on that platform, or a
            # placeholder that their first chat line on that platform claims (core/store.py)
            if not username:
                raise HTTPException(400, "Type their name on that platform")
            found = await _store().find_identity_by_name(platform, username)
            pid = found["platform_user_id"] if found else NAME_ID_PREFIX + username.lower()
        result = await _store().link_identity(
            user_id, platform, pid, username, body.display_name.strip(),
        )
        if isinstance(result, dict):
            result = {**result, "waiting_for_chat": pid.startswith(NAME_ID_PREFIX)}
        return result

    @router.post("/users/{user_id}/merge")
    async def merge_users(
        user_id: int,
        body: MergeBody,
        x_admin_token: Optional[str] = Header(None),
    ):
        _auth(x_admin_token)
        result = await _store().merge_users(user_id, body.absorb_user_id)
        if not result.get("ok"):
            raise HTTPException(400, result.get("error", "merge failed"))
        return result

    @router.post("/users/{user_id}/notes")
    async def set_notes(
        user_id: int,
        body: NotesBody,
        x_admin_token: Optional[str] = Header(None),
    ):
        _auth(x_admin_token)
        if not await _store().get_user(user_id):
            raise HTTPException(404, "User not found")
        await _store().set_notes(user_id, body.notes)
        return {"ok": True}

    @router.get("/chat")
    async def search_chat(
        user_id: Optional[int] = None,
        platform: str = "",
        q: str = "",
        limit: int = Query(200, ge=1, le=1000),
        offset: int = Query(0, ge=0),
        flagged: bool = False,
        flag: str = "",
        x_admin_token: Optional[str] = Header(None),
    ):
        """Chat log rows, newest first; each says ``flagged`` (sender is red-flagged) and
        ``flags`` (the custom flags they are on, comma-separated ids).
        ``flagged=1`` = only red-flagged chatters' lines; ``flag=<id>`` = only that custom flag's."""
        _auth(x_admin_token)
        return await _store().search_chat(
            user_id=user_id, platform=platform, q=q, limit=limit, offset=offset, flagged_only=flagged,
            flag=flag.strip()[:40],
        )

    @router.get("/chat/export")
    async def export_chat(
        user_id: Optional[int] = None,
        platform: str = "",
        q: str = "",
        flagged: bool = False,
        flag: str = "",
        older_than_days: float = Query(0, ge=0, le=36500),
        keep_flagged: bool = False,
        x_admin_token: Optional[str] = Header(None),
    ):
        _auth(x_admin_token)
        csv_text = await _store().export_chat_csv(user_id=user_id, platform=platform.strip().lower(),
                                                  q=q.strip(), flagged_only=flagged, flag=flag.strip()[:40],
                                                  older_than_days=older_than_days, keep_flagged=keep_flagged)
        filename = f"chat_user_{user_id}.csv" if user_id else "chat_all.csv"
        return Response(
            content=csv_text,
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @router.post("/chat/clear")
    async def clear_chat(body: ClearChatBody, x_admin_token: Optional[str] = Header(None)):
        """Delete saved chat lines (``dry_run`` only counts them). Returns ``count`` or ``deleted``."""
        _auth(x_admin_token)
        filters: Dict[str, Any] = {}
        if body.filtered:
            filters = {
                "user_id": body.user_id or None,
                "platform": body.platform.strip().lower(),
                "q": body.q.strip(),
                "flagged_only": body.flagged,
                "flag": body.flag.strip()[:40],
            }
        if body.dry_run:
            n = await _store().count_chat_to_clear(body.older_than_days, body.keep_flagged, **filters)
            return {"ok": True, "count": n}
        n = await _store().clear_chat(body.older_than_days, body.keep_flagged, **filters)
        return {"ok": True, "deleted": n}

    # ------------------------------------------------------------------
    # Paid list (core/paid.py): paid messages, tips and subs with a tick box
    # ------------------------------------------------------------------

    def _paid():
        paid = getattr(core_state, "paid", None)
        if paid is None:
            raise HTTPException(503, "Paid list not ready")
        return paid

    # Keep these filter names in sync with the Paid page's query string (admin/admin.js)
    def _paid_filters(status: str, since: Optional[float], until: Optional[float], platforms: str,
                      group: str, kinds: str, min: Optional[float], has_message: str, q: str, sort: str) -> dict:
        return {"status": status, "since": since, "until": until, "platforms": platforms, "group": group,
                "kinds": kinds, "min": min, "has_message": has_message, "q": q, "sort": sort}

    @router.get("/paid")
    async def list_paid(
        status: str = "open", since: Optional[float] = None, until: Optional[float] = None,
        platforms: str = "", group: str = "money", kinds: str = "", min: Optional[float] = None,
        has_message: str = "", q: str = "", sort: str = "oldest", when: str = "",
        limit: int = Query(500, ge=1, le=2000),
        x_admin_token: Optional[str] = Header(None),
    ):
        """Rows matching the filters, the totals per currency, and how many are still unticked.

        ``status`` open | done | all; ``since`` / ``until`` unix seconds; ``platforms`` and ``kinds``
        comma lists; ``group`` money | subs | all; ``min`` smallest amount in each row's own unit;
        ``has_message`` yes | no; ``sort`` oldest | newest | biggest."""
        _auth(x_admin_token)
        from core.paid import kind_catalog
        started = await _stream_started()
        if when == "stream" and since is None:
            # "This stream": since chat came back after a quiet gap (else since midnight)
            since = started or _midnight()
        out = await _paid().list(_paid_filters(status, since, until, platforms, group, kinds, min,
                                               has_message, q, sort), limit=limit)
        out["kinds"] = kind_catalog()
        out["stream_started"] = started
        return out

    def _midnight() -> float:
        """Today 00:00 local time, as unix seconds."""
        t = time.localtime()
        return time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))

    async def _stream_started() -> Optional[float]:
        """Start of the current stream (chat games' streams table), for the "This stream" filter."""
        store = getattr(core_state, "store", None)
        if store is None:
            return None

        def _q():
            with store._connect() as conn:
                row = conn.execute("SELECT started FROM streams ORDER BY id DESC LIMIT 1").fetchone()
                return float(row[0]) if row else None
        try:
            return await store._run(_q)
        except Exception:
            return None

    @router.get("/paid/count")
    async def paid_count(x_admin_token: Optional[str] = Header(None)):
        """Paid messages and tips not ticked yet (the Paid tab's badge)."""
        _auth(x_admin_token)
        return {"unticked": await _paid().unticked()}

    @router.post("/paid/tick")
    async def tick_paid(body: Dict[str, Any] = Body(default={}), x_admin_token: Optional[str] = Header(None)):
        """``{"ids": [1, 2], "done": true}``, or ``{"filters": {...}, "done": true}`` for every row
        the filters match ("Tick all shown")."""
        _auth(x_admin_token)
        done = bool(body.get("done", True))
        if isinstance(body.get("filters"), dict):
            f = dict(body["filters"])
            if f.get("when") == "stream" and f.get("since") in (None, ""):
                f["since"] = (await _stream_started()) or _midnight()
            n = await _paid().tick_matching(f, done)
        else:
            ids = body.get("ids") if isinstance(body.get("ids"), list) else []
            n = await _paid().tick(ids, done)
        return {"ok": True, "changed": n, "unticked": await _paid().unticked()}

    @router.post("/paid/delete-ticked")
    async def delete_ticked_paid(body: Dict[str, Any] = Body(default={}), x_admin_token: Optional[str] = Header(None)):
        """Delete ticked rows older than ``days`` (0 = every ticked row). Never runs on its own."""
        _auth(x_admin_token)
        try:
            days = float(body.get("days", 30))
        except (TypeError, ValueError):
            raise HTTPException(400, "days must be a number")
        return {"ok": True, "deleted": await _paid().delete_ticked(days)}

    @router.get("/paid/export")
    async def export_paid(
        status: str = "all", since: Optional[float] = None, until: Optional[float] = None,
        platforms: str = "", group: str = "", kinds: str = "", min: Optional[float] = None,
        has_message: str = "", q: str = "", sort: str = "oldest", when: str = "",
        x_admin_token: Optional[str] = Header(None),
    ):
        _auth(x_admin_token)
        if when == "stream" and since is None:
            since = (await _stream_started()) or _midnight()
        csv_text = await _paid().export_csv(_paid_filters(status, since, until, platforms, group, kinds, min,
                                                          has_message, q, sort))
        return Response(content=csv_text, media_type="text/csv",
                        headers={"Content-Disposition": 'attachment; filename="paid.csv"'})

    # ------------------------------------------------------------------
    # Config + commands editor (hybrid GUI)
    # ------------------------------------------------------------------

    @router.get("/config")
    async def get_config(x_admin_token: Optional[str] = Header(None)):
        """
        Return the effective config (defaults merged with file) plus
        file paths so the UI can show where it will save.

        Saved secrets are NOT sent (core/config_secrets.hide_secrets): their fields come back ""
        and ``secrets_set`` lists the dotted paths that hold one, for the form's "Saved (hidden)".
        """
        _auth(x_admin_token)
        # Prefer live in-memory config so the form matches the running process
        live = getattr(core_state, "config", None) or load_config()
        shown, secrets_set = hide_secrets(live)
        cfg_path, cmd_path = config_file_info()
        return {
            "config": shown,
            "secrets_set": secrets_set,
            "defaults": DEFAULTS,
            "config_path": cfg_path,
            "commands_path": cmd_path,
            "note": "Changes are written to disk and most apply at once. Saving says when "
            "something needs a Core restart (the port, switching a game on or off).",
        }

    @router.put("/config")
    async def put_config(
        body: ConfigSaveBody,
        x_admin_token: Optional[str] = Header(None),
    ):
        """Write config.yaml and hot-apply command groups, credits and chat platforms."""
        _auth(x_admin_token)
        if not isinstance(body.config, dict) or not body.config:
            raise HTTPException(400, "config object required")
        incoming = dict(body.config)
        # Preserve command_groups unless the payload includes them
        live = getattr(core_state, "config", None) or load_config()
        # The form sends the whole config it got from GET /config; the blocks below are the
        # ones other pages own, so the live copy wins over the form's (possibly stale) one.
        if "command_groups" not in incoming:
            if isinstance(live.get("command_groups"), dict):
                incoming["command_groups"] = live["command_groups"]
        # The admin token is never blanked or reset from the form: an empty or placeholder
        # value ("Reset form to defaults", a cleared box) keeps the token in use, or every
        # dashboard page would be locked out on the next call.
        keep_admin_token(incoming, live)
        # Secrets were never sent to the form (GET /config), so an empty one means "keep it";
        # only the ones ticked "Remove the saved one" are emptied (core/config_secrets.py)
        keep_secrets(incoming, live, body.clear_secrets)
        clean_platform_fields(incoming)
        # Reactions / chat games / picture settings are owned by their own pages; a stale form copy must not undo them
        for owned in ("reactions", "chat_games", "avatars", "red_flags"):
            if isinstance(live.get(owned), dict):
                incoming[owned] = live[owned]
        # Credits on/off belongs to the Credits page (PUT /credits/enabled)
        live_credits = live.get("credits")
        if isinstance(live_credits, dict) and "enabled" in live_credits:
            section = dict(incoming.get("credits") or {})
            section["enabled"] = bool(live_credits["enabled"])
            incoming["credits"] = section
        # Plugins' "market" fields are owned by the Gamer Stonks page (saved there, applied live)
        for m in plugin_manifest.installed():
            section = incoming.get(m.id)
            if not isinstance(section, dict):
                continue
            section = copy.deepcopy(section)
            for field in (m.get("market") or {}).get("fields") or []:
                key = str(field.get("key") or "")
                current = _get_path(live.get(m.id) or {}, key)
                if key and current is not None:
                    _set_path(section, key, copy.deepcopy(current))
            incoming[m.id] = section
        try:
            path = save_config(incoming)
        except Exception as e:
            log.exception("save_config failed")
            raise HTTPException(500, f"Failed to save config: {e}") from e
        # Update in-memory view so subsequent GETs match disk
        # (game integrations and the port still need a restart)
        try:
            core_state.config = load_config()
        except Exception:
            pass
        groups_note = ""
        refresh = getattr(core_state, "refresh_command_groups", None)
        if callable(refresh):
            try:
                active = refresh()
                groups_note = f" Command groups hot-applied: {', '.join(active)}."
            except Exception:
                log.exception("refresh_command_groups after config save failed")
        credits_note = ""
        apply_credits = getattr(core_state, "apply_credits", None)
        if callable(apply_credits):
            try:
                info = apply_credits()
                credits_note = f" Credits {'on' if info.get('enabled') else 'off'}."
            except Exception:
                log.exception("apply_credits after config save failed")
        platforms_note = ""
        platforms_info = None
        apply_platforms = getattr(core_state, "apply_platforms", None)
        if callable(apply_platforms):
            try:
                platforms_info = await apply_platforms()
                changed = platforms_info.get("changed") or []
                if changed:
                    platforms_note = f" Reconnected {', '.join(changed)}."
            except Exception:
                log.exception("apply_platforms after config save failed")
                platforms_note = " Chat platforms could not be applied, see the Core log."
        pending = restart_info(core_state)
        restart_note = (" Restart Core to apply: " + "; ".join(pending) + ".") if pending else ""
        return {
            "ok": True,
            "path": str(path),
            "message": "Saved." + platforms_note + groups_note + credits_note + restart_note,
            "platforms": platforms_info,
            "restart_needed": pending,
            "can_restart": _can_restart(),
        }

    @router.post("/restart")
    async def restart_core(x_admin_token: Optional[str] = Header(None)):
        """Restart Stream Core (only when it can come back by itself, see core/restart.py)."""
        _auth(x_admin_token)
        ok, _how = _can_restart_raw()
        request = getattr(core_state, "request_restart", None)
        if not ok or not callable(request):
            pending = restart_info(core_state)
            what = ("; ".join(pending)) if pending else "the settings you changed"
            raise HTTPException(
                409,
                "Core can't restart itself from here. Close the Stream Core window and double-click "
                f"START Stream Core.bat again to apply: {what}.",
            )
        request()
        return {"ok": True, "message": "Restarting Stream Core… this page reconnects in a few seconds."}

    @router.post("/platforms/youtube/video")
    async def set_youtube_video(body: YouTubeVideoBody, x_admin_token: Optional[str] = Header(None)):
        """Live controls box: take any YouTube link (or id), save youtube.video_id, reconnect."""
        _auth(x_admin_token)
        from core.platform_links import youtube_video_id

        vid = youtube_video_id(body.video)
        if not vid:
            raise HTTPException(
                400,
                "That doesn't look like a YouTube video link. Paste the link of your live stream "
                "(youtube.com/watch?v=…, youtu.be/…, youtube.com/live/… or a Studio link).",
            )
        live = copy.deepcopy(getattr(core_state, "config", None) or load_config())
        yt = dict(live.get("youtube") or {})
        yt["video_id"] = vid
        live["youtube"] = yt
        try:
            save_config(live)
        except Exception as e:
            log.exception("save_config failed")
            raise HTTPException(500, f"Could not save the video: {e}") from e
        try:
            core_state.config = load_config()
        except Exception:
            core_state.config = live
        apply_platforms = getattr(core_state, "apply_platforms", None)
        info = {}
        if callable(apply_platforms) and yt.get("enabled"):
            info = await apply_platforms(force=("youtube",))
        msg = f"YouTube video set to {vid}."
        if not yt.get("enabled"):
            msg += " YouTube chat is off: switch it on under Settings → Core + chat platforms."
        else:
            msg += " Connecting… (it keeps trying until the stream is live)."
        return {"ok": True, "video_id": vid, "message": msg, **info}

    @router.post("/platforms/{name}/reconnect")
    async def reconnect_platform(name: str, x_admin_token: Optional[str] = Header(None)):
        """Stop and start one chat platform with the current config (no Core restart)."""
        _auth(x_admin_token)
        name = (name or "").lower().strip()
        if name not in ("kick", "twitch", "youtube"):
            raise HTTPException(404, f"Unknown platform '{name}'")
        apply_platforms = getattr(core_state, "apply_platforms", None)
        if not callable(apply_platforms):
            raise HTTPException(503, "Core apply_platforms not wired — restart Stream Core")
        info = await apply_platforms(force=(name,))
        running = name in (info.get("running") or [])
        enabled = bool(((core_state.config or {}).get(name) or {}).get("enabled"))
        if running:
            msg = f"{name} reconnected."
        elif enabled:
            msg = f"{name} is enabled but did not start. Check the channel settings and the Core log."
        else:
            msg = f"{name} is off (enable it in Config)."
        return {"ok": running or not enabled, "running": running, "message": msg, **info}

    # ------------------------------------------------------------------
    # Twitch sign-in (device code). Never returns the tokens themselves.
    # ------------------------------------------------------------------

    def _twitch_auth():
        """The shared TwitchAuth (adapters/twitch_auth.py), configured from the live config."""
        from adapters.twitch_auth import get_auth

        return get_auth(getattr(core_state, "config", None) or load_config())

    @router.get("/twitch/auth")
    async def twitch_auth_status(x_admin_token: Optional[str] = Header(None)):
        """Connected? As whom? Is a sign-in code waiting to be entered?"""
        _auth(x_admin_token)
        from adapters.twitch_eventsub import status as paid_status

        return {**_twitch_auth().status(), "paid_events": paid_status()}

    @router.post("/twitch/auth/start")
    async def twitch_auth_start(x_admin_token: Optional[str] = Header(None)):
        """Ask Twitch for a sign-in code; Core polls in the background until it is entered."""
        _auth(x_admin_token)
        return await _twitch_auth().start_login()

    @router.post("/twitch/auth/cancel")
    async def twitch_auth_cancel(x_admin_token: Optional[str] = Header(None)):
        """Stop waiting for the code to be typed at twitch.tv/activate."""
        _auth(x_admin_token)
        auth = _twitch_auth()
        auth.cancel_login()
        return auth.status()

    @router.post("/twitch/auth/disconnect")
    async def twitch_auth_disconnect(x_admin_token: Optional[str] = Header(None)):
        """Revoke the token at Twitch and delete data/twitch_token.json."""
        _auth(x_admin_token)
        auth = _twitch_auth()
        await auth.disconnect()
        return auth.status()

    @router.post("/twitch/auth/test")
    async def twitch_auth_test(x_admin_token: Optional[str] = Header(None)):
        """Send test message: post one line into the Twitch chat Core reads, as the signed-in account."""
        _auth(x_admin_token)
        auth = _twitch_auth()
        adapter = (getattr(core_state, "adapters", None) or {}).get("twitch")
        if adapter is None:
            return {**auth.status(), "test_ok": False,
                    "test_message": "Twitch chat isn't running. Tick Enabled, set the channel and press Save."}
        ok, why = adapter.can_send()
        if ok:
            ok = await adapter.send_message("Stream Core is connected to Twitch chat.")
            why = adapter.last_send_error
        return {**auth.status(), "test_ok": ok,
                "test_message": "Sent. Look in your Twitch chat." if ok else why}

    # ------------------------------------------------------------------
    # YouTube sign-in (the streamer's own Google client, device code). Never returns tokens
    # or the secret. Only for posting replies into the live chat (adapters/youtube_auth.py).
    # ------------------------------------------------------------------

    def _youtube_auth():
        """The shared YouTubeAuth, configured from the live config."""
        from adapters.youtube_auth import get_auth

        return get_auth(getattr(core_state, "config", None) or load_config())

    @router.get("/youtube/auth")
    async def youtube_auth_status(x_admin_token: Optional[str] = Header(None)):
        """Connected? As which channel? Is a code waiting to be typed at google.com/device?"""
        _auth(x_admin_token)
        return _youtube_auth().status()

    @router.post("/youtube/auth/start")
    async def youtube_auth_start(x_admin_token: Optional[str] = Header(None)):
        """Ask Google for a sign-in code; Core polls in the background until it is entered."""
        _auth(x_admin_token)
        return await _youtube_auth().start_login()

    @router.post("/youtube/auth/cancel")
    async def youtube_auth_cancel(x_admin_token: Optional[str] = Header(None)):
        """Stop waiting for the code."""
        _auth(x_admin_token)
        auth = _youtube_auth()
        auth.cancel_login()
        return auth.status()

    @router.post("/youtube/auth/disconnect")
    async def youtube_auth_disconnect(x_admin_token: Optional[str] = Header(None)):
        """Revoke the token at Google and delete data/youtube_token.json."""
        _auth(x_admin_token)
        auth = _youtube_auth()
        await auth.disconnect()
        return auth.status()

    @router.post("/youtube/auth/test")
    async def youtube_auth_test(x_admin_token: Optional[str] = Header(None)):
        """Send test message: post one line into the current stream's live chat (50 quota units)."""
        _auth(x_admin_token)
        auth = _youtube_auth()
        adapter = (getattr(core_state, "adapters", None) or {}).get("youtube")
        if adapter is None:
            return {**auth.status(), "test_ok": False,
                    "test_message": "YouTube chat isn't running. Tick Enabled, set the live video and press Save."}
        ok, why = adapter.can_send()
        if ok:
            ok = await adapter.send_message("Stream Core is connected to YouTube chat.")
            why = adapter.last_send_error
        return {**auth.status(), "test_ok": ok,
                "test_message": "Sent. Look in your YouTube live chat." if ok else why}

    # ------------------------------------------------------------------
    # Kick sign-in (the streamer's own Kick app, OAuth code + PKCE). Never returns tokens or
    # the secret. Kick sends the browser back to /kick/callback, served by api/server.py.
    # ------------------------------------------------------------------

    def _kick_auth():
        """The shared KickAuth (adapters/kick_auth.py), configured from the live config."""
        from adapters.kick_auth import get_auth

        return get_auth(getattr(core_state, "config", None) or load_config())

    @router.get("/kick/auth")
    async def kick_auth_status(x_admin_token: Optional[str] = Header(None)):
        """Connected? As whom? Is the Kick app filled in, and which Redirect URL must it have?"""
        _auth(x_admin_token)
        return _kick_auth().status()

    @router.post("/kick/auth/start")
    async def kick_auth_start(x_admin_token: Optional[str] = Header(None)):
        """Start a sign-in: the answer's pending.authorize_url is opened by the dashboard in a new tab."""
        _auth(x_admin_token)
        return _kick_auth().start_login()

    @router.post("/kick/auth/cancel")
    async def kick_auth_cancel(x_admin_token: Optional[str] = Header(None)):
        """Stop waiting for the Kick tab to come back."""
        _auth(x_admin_token)
        auth = _kick_auth()
        auth.cancel_login()
        return auth.status()

    @router.post("/kick/auth/disconnect")
    async def kick_auth_disconnect(x_admin_token: Optional[str] = Header(None)):
        """Revoke the token at Kick and delete data/kick_token.json."""
        _auth(x_admin_token)
        auth = _kick_auth()
        await auth.disconnect()
        return auth.status()

    @router.post("/kick/auth/test")
    async def kick_auth_test(x_admin_token: Optional[str] = Header(None)):
        """Send test message: post one line into the signed-in streamer's Kick chat."""
        _auth(x_admin_token)
        auth = _kick_auth()
        ok, why = await auth.send_chat("Stream Core is connected to Kick chat.")
        return {**auth.status(), "test_ok": ok,
                "test_message": "Sent. Look in your Kick chat." if ok else why}

    @router.get("/commands")
    async def get_commands(x_admin_token: Optional[str] = Header(None)):
        """commands.json plus the plugins' default commands, for the Commands editor."""
        _auth(x_admin_token)
        cmds = load_commands()
        # Game plugins' default commands show too (marked with "plugin"); editing one and saving
        # writes it into commands.json, which then wins over the plugin's copy
        for name, data in plugin_manifest.default_commands().items():
            if name not in cmds:
                cmds[name] = {**data, "plugin": str(data.get("group") or "")}
        _, cmd_path = config_file_info()
        router = getattr(core_state, "router", None)
        return {
            "commands": cmds,
            "commands_path": cmd_path,
            "conflicts": list(getattr(router, "conflicts", []) or []),
            "groups_active": sorted(getattr(router, "enabled_groups", {"core"})),
            "note": "Save hot-reloads commands into the running process.",
        }

    @router.put("/commands")
    async def put_commands(
        body: CommandsSaveBody,
        x_admin_token: Optional[str] = Header(None),
    ):
        """Write commands.json and hot-reload the router."""
        _auth(x_admin_token)
        if not isinstance(body.commands, dict):
            raise HTTPException(400, "commands object required")
        for name, defn in body.commands.items():
            if not isinstance(defn, dict):
                raise HTTPException(400, f"Command '{name}' must be an object")
        # Unchanged game-plugin commands stay with their plugin (not copied into commands.json)
        plugin_defaults = plugin_manifest.default_commands()
        to_save = {}
        for name, defn in body.commands.items():
            clean = {k: v for k, v in defn.items() if k != "plugin"}
            if name in plugin_defaults and clean == plugin_defaults[name]:
                continue
            to_save[name] = clean
        try:
            path = save_commands(to_save)
        except Exception as e:
            log.exception("save_commands failed")
            raise HTTPException(500, f"Failed to save commands: {e}") from e
        info = {}
        reload_fn = getattr(core_state, "reload_commands", None)
        if callable(reload_fn):
            try:
                info = reload_fn() or {}
            except Exception as e:
                log.exception("hot-reload commands failed")
                raise HTTPException(500, f"Saved but reload failed: {e}") from e
        conflicts = info.get("conflicts") or []
        msg = f"Saved and hot-reloaded {info.get('loaded', '?')} commands."
        if conflicts:
            msg += f" {len(conflicts)} name/alias conflict(s) — see details."
        return {
            "ok": True,
            "path": str(path),
            "message": msg,
            "conflicts": conflicts,
            "groups_active": info.get("groups_active") or [],
        }

    @router.get("/command-groups")
    async def get_command_groups(x_admin_token: Optional[str] = Header(None)):
        """Every command group with its on/off and binding, and which are active right now."""
        _auth(x_admin_token)
        cfg = getattr(core_state, "config", None) or load_config()
        router = getattr(core_state, "router", None)
        extra = router.known_groups() if router else set()
        games = list((getattr(core_state, "games", None) or {}).keys())
        return {
            "groups": catalog_status(cfg, games, extra),
            "active": sorted(getattr(router, "enabled_groups", {"core"})),
            "conflicts": list(getattr(router, "conflicts", []) or []),
            "bind_options": ["", "points"] + plugin_manifest.installed_ids(),
        }

    @router.put("/command-groups")
    async def put_command_groups(
        body: CommandGroupsSaveBody,
        x_admin_token: Optional[str] = Header(None),
    ):
        """Write command_groups into config.yaml and hot-apply enablement."""
        _auth(x_admin_token)
        if not isinstance(body.groups, dict):
            raise HTTPException(400, "groups object required")
        cleaned = {}
        for raw_name, spec in body.groups.items():
            name = str(raw_name or "").strip().lower()
            if not name:
                continue
            if not isinstance(spec, dict):
                raise HTTPException(400, f"Group '{name}' must be an object")
            cleaned[name] = spec
        if "core" not in cleaned:
            cleaned["core"] = {"enabled": True, "always": True, "bind": None}
        live = getattr(core_state, "config", None) or load_config()
        live = dict(live)
        live["command_groups"] = cleaned
        try:
            path = save_config(live)
            core_state.config = load_config()
        except Exception as e:
            log.exception("save command_groups failed")
            raise HTTPException(500, f"Failed to save groups: {e}") from e
        active = []
        refresh = getattr(core_state, "refresh_command_groups", None)
        if callable(refresh):
            active = refresh()
        cfg = core_state.config
        router = getattr(core_state, "router", None)
        extra = router.known_groups() if router else set()
        games = list((getattr(core_state, "games", None) or {}).keys())
        return {
            "ok": True,
            "path": str(path),
            "message": "Groups saved and hot-applied. No Core restart needed.",
            "groups": catalog_status(cfg, games, extra),
            "active": active,
        }

    @router.post("/command-groups/reload")
    async def reload_command_groups(x_admin_token: Optional[str] = Header(None)):
        """Recompute groups + optionally reload commands.json without a save."""
        _auth(x_admin_token)
        reload_fn = getattr(core_state, "reload_commands", None)
        info = {}
        if callable(reload_fn):
            info = reload_fn() or {}
        else:
            refresh = getattr(core_state, "refresh_command_groups", None)
            if callable(refresh):
                info["groups_active"] = refresh()
        return {"ok": True, **info}

    # ------------------------------------------------------------------
    # Chat reactions (Config → Reactions)
    # ------------------------------------------------------------------

    def _reactions():
        eng = getattr(core_state, "reactions", None)
        if eng is None:
            raise HTTPException(503, "Reactions engine not ready")
        return eng

    def _reaction_conflicts(cfg: dict) -> list:
        """Reaction command tokens that a commands.json entry already owns (router wins)."""
        router = getattr(core_state, "router", None)
        out = []
        seen: Dict[str, str] = {}
        for e in cfg.get("entries") or []:
            for tok in e.get("commands") or []:
                if tok in seen:
                    out.append({"token": tok, "winner": seen[tok], "loser": e["id"], "reason": "used by two reactions"})
                    continue
                seen[tok] = e["id"]
                if tok == "permit" or (router and router.find(tok)):
                    owner = "permit" if tok == "permit" else router.find(tok).name
                    out.append({"token": tok, "winner": f"command {owner}", "loser": e["id"],
                                "reason": "chat command with this name wins"})
        for tok in (cfg.get("opt_out_command"), cfg.get("opt_in_command"), cfg.get("targets_command")):
            if tok and (tok == "permit" or (router and router.find(tok))):
                out.append({"token": tok, "winner": "chat command", "loser": "reactions built-in",
                            "reason": "rename the reactions command"})
        return out

    @router.get("/reactions")
    async def get_reactions(x_admin_token: Optional[str] = Header(None)):
        """The reactions block (normalized), available effects, live status and name conflicts."""
        _auth(x_admin_token)
        from core.reactions import normalize_config

        eng = _reactions()
        live = getattr(core_state, "config", None) or load_config()
        cfg = normalize_config(live.get("reactions"))
        return {
            "reactions": cfg,
            "effects": eng.known_effects(),
            "status": eng.status(),
            "conflicts": _reaction_conflicts(cfg),
            "prefix": getattr(getattr(core_state, "router", None), "prefix", "!"),
        }

    @router.put("/reactions")
    async def put_reactions(body: Dict[str, Any], x_admin_token: Optional[str] = Header(None)):
        """Write the reactions block into config.yaml (merge) and hot-apply."""
        _auth(x_admin_token)
        from core.reactions import normalize_config

        raw = body.get("reactions") if isinstance(body.get("reactions"), dict) else body
        if not isinstance(raw, dict):
            raise HTTPException(400, "reactions object required")
        cfg = normalize_config(raw)
        live = dict(getattr(core_state, "config", None) or load_config())
        live["reactions"] = cfg
        try:
            path = save_config(live)
            core_state.config = load_config()
        except Exception as e:
            log.exception("save reactions failed")
            raise HTTPException(500, f"Failed to save reactions: {e}") from e
        refresh = getattr(core_state, "refresh_command_groups", None)
        if callable(refresh):
            try:
                refresh()
            except Exception:
                log.exception("refresh_command_groups after reactions save failed")
        eng = _reactions()
        warn = [s["id"] + ": " + s["why"] for s in eng.status()["entries"] if not s["usable"] and s["why"] != "disabled"]
        msg = f"Saved {len(cfg['entries'])} reactions — live now, no restart."
        if warn:
            msg += " Not usable: " + "; ".join(warn) + "."
        return {
            "ok": True,
            "path": str(path),
            "message": msg,
            "reactions": cfg,
            "status": eng.status(),
            "conflicts": _reaction_conflicts(cfg),
        }

    # Reaction pictures (objects "img:<name>"): list, upload (base64 JSON), delete uploads
    def _images():
        lib = getattr(_reactions(), "images", None)
        if lib is None:
            raise HTTPException(503, "Reaction images not available")
        return lib

    @router.get("/reactions/images")
    async def list_reaction_images(x_admin_token: Optional[str] = Header(None)):
        """Built-in and stored pictures a reaction can throw, and the upload size limit."""
        _auth(x_admin_token)
        from core.reaction_images import MAX_BYTES

        return {"images": sorted(_images().list(), key=lambda i: i["name"]), "max_bytes": MAX_BYTES}

    @router.post("/reactions/images")
    async def upload_reaction_image(body: Dict[str, Any] = Body(default={}), x_admin_token: Optional[str] = Header(None)):
        """{name, data} where data is the file as base64 (a data: URL is fine). Lands in Stored
        files under exactly that name; a name taken by a different stored file is refused."""
        _auth(x_admin_token)
        lib = _images()
        try:
            info = lib.save_base64(str(body.get("name") or ""), str(body.get("data") or ""))
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return {"ok": True, "image": info, "images": sorted(lib.list(), key=lambda i: i["name"])}

    @router.delete("/reactions/images/{name}")
    async def delete_reaction_image(name: str, x_admin_token: Optional[str] = Header(None)):
        """Delete an older custom upload (built-in and Stored files pictures are refused)."""
        _auth(x_admin_token)
        lib = _images()
        if not lib.delete(name):
            raise HTTPException(404, "Built-in pictures stay, and stored ones are deleted on the Stored files page "
                                     "(they may be used elsewhere).")
        return {"ok": True, "images": sorted(lib.list(), key=lambda i: i["name"])}

    @router.post("/reactions/test")
    async def test_reaction(body: Dict[str, Any], x_admin_token: Optional[str] = Header(None)):
        """Fire one reaction as a fake chatter. Free, skips permissions; cooldowns still apply."""
        _auth(x_admin_token)
        eng = _reactions()
        rid = str(body.get("id") or "").strip().lower()
        entry = next((e for e in eng.cfg["entries"] if e["id"] == rid), None)
        if entry is None:
            raise HTTPException(404, f"No reaction '{rid}' (save first?)")
        entry = {**entry, "enabled": True, "permission": "public", "require": [], "cost": 0}
        plat = str(body.get("platform") or "twitch").lower()
        try:
            platform = Platform(plat)
        except ValueError:
            platform = Platform.TWITCH
        user = ChatUser(
            platform=platform,
            id=str(body.get("username") or "TestViewer").lower(),
            username=str(body.get("username") or "TestViewer"),
            display_name=str(body.get("username") or "TestViewer"),
            color="#ff8a3d",
        )
        target = str(body.get("target") or "").strip()
        event = ChatEvent(platform=platform, user=user, message=f"(admin test) {target}".strip())
        if bool(body.get("reset_cooldowns", True)):
            eng.gate.clear()
        from core.reactions import _uses_args
        if _uses_args(entry) and not entry["targets"]:
            # sign-style reactions: the Target box is the text
            result = await eng.fire(entry, event, target_words=[], count=1, via="admin", free=True,
                                    text=target or "Hello chat!")
        else:
            result = await eng.fire(entry, event, target_words=[target] if target else [],
                                    count=int(body.get("count") or 1), via="admin", free=True)
        return {**result, "status": eng.status()}

    # ------------------------------------------------------------------
    # Chat games + crowd moments (page: Chat games)
    # ------------------------------------------------------------------

    def _games():
        eng = getattr(core_state, "chat_games", None)
        if eng is None:
            raise HTTPException(503, "Chat games not ready")
        return eng

    def _games_conflicts(eng) -> list:
        """Game commands that a chat command or a reaction already owns (they win)."""
        router = getattr(core_state, "router", None)
        rx = getattr(core_state, "reactions", None)
        rx_tokens = rx.command_tokens() if rx is not None else {}
        out = []
        for name, (feature, _h) in sorted(eng.command_table().items()):
            if name == "permit" or (router and router.find(name)):
                out.append({"token": name, "feature": feature.KEY, "winner": "chat command"})
            elif name in rx_tokens:
                out.append({"token": name, "feature": feature.KEY, "winner": f"reaction {rx_tokens[name].lstrip('@')}"})
        return out

    @router.get("/chat_games")
    async def get_chat_games(x_admin_token: Optional[str] = Header(None)):
        """The chat_games block, the form description the page draws, status and conflicts."""
        _auth(x_admin_token)
        from core.chat_games import FORM, normalize_config

        eng = _games()
        live = getattr(core_state, "config", None) or load_config()
        return {
            "chat_games": normalize_config(live.get("chat_games")),
            "form": FORM,
            "status": eng.status(),
            "conflicts": _games_conflicts(eng),
            "prefix": getattr(getattr(core_state, "router", None), "prefix", "!"),
        }

    @router.put("/chat_games")
    async def put_chat_games(body: Dict[str, Any], x_admin_token: Optional[str] = Header(None)):
        """Write the chat_games block into config.yaml (merge) and hot-apply."""
        _auth(x_admin_token)
        from core.chat_games import normalize_config

        raw = body.get("chat_games") if isinstance(body.get("chat_games"), dict) else body
        if not isinstance(raw, dict):
            raise HTTPException(400, "chat_games object required")
        cfg = normalize_config(raw)
        live = dict(getattr(core_state, "config", None) or load_config())
        live["chat_games"] = cfg
        try:
            path = save_config(live)
            core_state.config = load_config()
        except Exception as e:
            log.exception("save chat games failed")
            raise HTTPException(500, f"Failed to save chat games: {e}") from e
        refresh = getattr(core_state, "refresh_command_groups", None)
        if callable(refresh):
            try:
                refresh()
            except Exception:
                log.exception("refresh_command_groups after chat games save failed")
        eng = _games()
        eng.invalidate()
        st = eng.status()
        msg = "Saved — live now, no restart."
        if cfg["enabled"] and not st["active"]:
            msg += " The chat_games command group is off (Settings → Command groups)."
        if cfg["enabled"] and not st["points_enabled"]:
            msg += " Points are off, so predictions, duels, slots, heists, !claim and bumps won't run."
        return {"ok": True, "path": str(path), "message": msg, "chat_games": cfg, "status": st,
                "conflicts": _games_conflicts(eng)}

    @router.post("/chat_games/action")
    async def chat_games_action(body: Dict[str, Any] = Body(default={}), x_admin_token: Optional[str] = Header(None)):
        """Live buttons: {feature, action, ...} e.g. poll/open, predict/win, trivia/ask, stream/new."""
        _auth(x_admin_token)
        eng = _games()
        res = await eng.admin_action(str(body.get("feature") or ""), str(body.get("action") or ""), body)
        return {**res, "status": eng.status()}

    @router.post("/chat_games/simulate")
    async def chat_games_simulate(body: Dict[str, Any] = Body(default={}), x_admin_token: Optional[str] = Header(None)):
        """A test chat line through the whole live path (reactions, chat games, overlays)."""
        _auth(x_admin_token)
        core = getattr(core_state, "core", None)
        if core is None:
            raise HTTPException(503, "Core not ready")
        text = str(body.get("message") or "").strip()
        if not text:
            raise HTTPException(400, "message required")
        name = str(body.get("username") or "TestViewer").strip()[:25] or "TestViewer"
        try:
            platform = Platform(str(body.get("platform") or "kick").lower())
        except ValueError:
            platform = Platform.KICK
        user = ChatUser(platform=platform, id=f"test-{name.lower()}", username=name, display_name=name,
                        is_mod=bool(body.get("is_mod")), color="#8fd3ff")
        event = ChatEvent(platform=platform, user=user, message=text, message_id=f"test-{time.time()}")
        await core._on_chat(event)
        return {"ok": True, "status": _games().status()}

    @router.post("/stage")
    async def stage_command(body: Dict[str, Any] = Body(default={}), x_admin_token: Optional[str] = Header(None)):
        """Stream Rooms' stage: {"action": "curtain", "value": "open" | "close" | "reveal" | "toggle"}."""
        _auth(x_admin_token)
        action = str(body.get("action") or "curtain")
        value = str(body.get("value") or "")
        if action != "curtain" or value not in ("open", "close", "reveal", "toggle"):
            raise HTTPException(400, "action curtain, value open / close / reveal / toggle")
        eng = _reactions()
        if not await eng.send_stage(action, value):
            raise HTTPException(409, "Stream Rooms isn't connected")
        return {"ok": True, "stage": eng.stage_state}

    @router.get("/rooms")
    async def rooms_card(x_admin_token: Optional[str] = Header(None)):
        """The Live page "Stream Rooms" card: {connected, state} (state = Stream Rooms' last
        rooms_state packet, core/reactions.py clean_rooms_state; null until it has sent one)."""
        _auth(x_admin_token)
        eng = _reactions()
        return {"connected": bool(eng.game_clients), "state": eng.rooms_state}

    @router.post("/rooms")
    async def rooms_command(body: Dict[str, Any] = Body(default={}), x_admin_token: Optional[str] = Header(None)):
        """A button on the Stream Rooms card: {"action": one of ROOMS_ACTIONS, "value": ...}.
        Sent to the game as a "stage" packet (stream-rooms core/rooms_remote.gd runs it)."""
        _auth(x_admin_token)
        from core.reactions import ROOMS_ACTIONS
        action = str(body.get("action") or "")
        value = body.get("value", "")
        check = ROOMS_ACTIONS.get(action)
        if check is None or not check(value):
            raise HTTPException(400, "unknown action or bad value")
        eng = _reactions()
        if not await eng.send_stage(action, value):
            raise HTTPException(409, "Stream Rooms isn't connected")
        return {"ok": True}

    # ── Share to Stream Rooms (the sender page inside the dashboard) ──
    # The Live page's "Share to Stream Rooms" card (admin/rooms-sender.js) runs Stream Rooms' sender
    # page inside the dashboard. The game serves that page only to 127.0.0.1 and writes its stream key
    # into it (stream-rooms core/capture_server.gd), and other web pages may not read it (no CORS). So
    # Core reads it server side from the address the game gave in its rooms_state ("sources" ->
    # "sender_url", which clean_rooms_state only keeps when it is http://127.0.0.1:<port>/) and hands
    # it to the signed-in dashboard. Nothing new is exposed: the dashboard can already put anything on
    # the big screen through the rooms actions.
    SENDER_FETCH_TIMEOUT_S = 4.0
    SENDER_PAGE_MAX_BYTES = 2 * 1024 * 1024   # the page is ~80 KB; anything far bigger isn't it

    def _sender_url() -> str:
        """The game's sender page address from its last rooms_state, or 409 while no game is linked."""
        eng = _reactions()
        url = ((eng.rooms_state or {}).get("sources") or {}).get("sender_url") or ""
        if not eng.game_clients or not url:
            raise HTTPException(409, "Stream Rooms isn't connected")
        return url

    async def _sender_get(path: str) -> str:
        """GET <sender_url><path> from the game (Host 127.0.0.1, no Origin: the game's own checks pass)."""
        import httpx
        url = _sender_url()
        try:
            async with httpx.AsyncClient(timeout=SENDER_FETCH_TIMEOUT_S, follow_redirects=False) as client:
                r = await client.get(url + path)
        except httpx.HTTPError as e:
            raise HTTPException(502, f"Couldn't reach Stream Rooms' sender page: {e.__class__.__name__}")
        if r.status_code != 200 or len(r.content) > SENDER_PAGE_MAX_BYTES:
            raise HTTPException(502, f"Stream Rooms' sender page answered {r.status_code}")
        return r.text

    @router.get("/rooms/sender-page")
    async def rooms_sender_page(x_admin_token: Optional[str] = Header(None)):
        """{html, base}: the game's sender page (with this run's key in it), with a <base href> to the
        game's address added so its /vdoninja-sdk.min.js and /backdrop links still go to the game.
        admin/rooms-sender.js loads it into a same-origin frame (srcdoc)."""
        _auth(x_admin_token)
        html = await _sender_get("")
        base = _sender_url()
        tag = f'<base href="{base}">'
        i = html.lower().find("<head>")
        html = html[: i + 6] + tag + html[i + 6:] if i >= 0 else tag + html
        return {"html": html, "base": base}

    @router.get("/rooms/sender-key")
    async def rooms_sender_key(x_admin_token: Optional[str] = Header(None)):
        """{key}: the game's current stream key (its /key), for a dashboard sender page that was open
        while the game restarted (web/sender.html refreshKey through window.RoomsSenderHost.fetchKey)."""
        _auth(x_admin_token)
        key = (await _sender_get("key")).strip()
        if not key or len(key) > 200:
            raise HTTPException(502, "Stream Rooms gave no key")
        return {"key": key}

    @router.get("/rooms/settings")
    async def rooms_settings(x_admin_token: Optional[str] = Header(None)):
        """Setup > Stream Rooms pages: {connected, schema, values, defaults} (Stream Rooms' panel
        settings, core/reactions.py clean_rooms_settings; empty lists until the game has sent them)."""
        _auth(x_admin_token)
        eng = _reactions()
        st = eng.rooms_settings or {}
        return {"connected": bool(eng.game_clients), "schema": st.get("schema", []),
                "values": st.get("values", {}), "defaults": st.get("defaults", {}), "ts": st.get("ts", 0)}

    @router.post("/rooms/set")
    async def rooms_set(body: Dict[str, Any] = Body(default={}), x_admin_token: Optional[str] = Header(None)):
        """One Stream Rooms setting from Setup > Stream Rooms or a pinned control: {"key", "value"}."""
        _auth(x_admin_token)
        ok, why = await _reactions().send_rooms_setting(str(body.get("key") or ""), body.get("value"))
        if not ok:
            raise HTTPException(409 if "connected" in why else 400, why)
        return {"ok": True}

    def _prefs():
        """data/dashboard_prefs.json (core/dashboard_prefs.py): the Live layout, pins and scenes.
        In Core's data folder (the reactions engine's, so tests with a temp folder stay in it)."""
        from core.dashboard_prefs import DashboardPrefs
        eng = getattr(core_state, "reactions", None)
        folder = getattr(eng, "data_dir", None) or (_CORE_ROOT / "data")
        return DashboardPrefs(folder)

    @router.get("/help")
    async def help_text(x_admin_token: Optional[str] = Header(None)):
        """The user manual (docs/manual/MANUAL.md) for the dashboard's help panel and Ctrl+K search
        (admin/live-extras.js splits it into sections)."""
        _auth(x_admin_token)
        path = _CORE_ROOT / "docs" / "manual" / "MANUAL.md"
        try:
            return {"markdown": path.read_text(encoding="utf-8")}
        except OSError:
            return {"markdown": ""}

    @router.get("/dashboard-prefs")
    async def dashboard_prefs_get(x_admin_token: Optional[str] = Header(None)):
        """Live page layout (Arrange), pinned Stream Rooms settings and scenes."""
        _auth(x_admin_token)
        return _prefs().load()

    @router.put("/dashboard-prefs")
    async def dashboard_prefs_put(body: Dict[str, Any] = Body(default={}), x_admin_token: Optional[str] = Header(None)):
        """Save some of them: only the top-level keys sent change (core/dashboard_prefs.py update)."""
        _auth(x_admin_token)
        return _prefs().update(body)

    @router.post("/rooms/scene")
    async def rooms_scene(body: Dict[str, Any] = Body(default={}), x_admin_token: Optional[str] = Header(None)):
        """Run a scene ({"id"}): its steps in order (a Stream Rooms setting, a card action or the
        curtain). Steps that fail are listed; the rest still run."""
        _auth(x_admin_token)
        from core.reactions import ROOMS_ACTIONS
        sid = str(body.get("id") or "")
        scene = next((sc for sc in _prefs().load()["scenes"] if sc["id"] == sid), None)
        if scene is None:
            raise HTTPException(404, "No such scene")
        eng = _reactions()
        if not eng.game_clients:
            raise HTTPException(409, "Stream Rooms isn't connected")
        failed = []
        for i, st in enumerate(scene["steps"]):
            ok = False
            if st["kind"] == "set":
                ok, _why = await eng.send_rooms_setting(st["key"], st["value"])
            elif st["kind"] == "cmd":
                check = ROOMS_ACTIONS.get(st["action"])
                ok = bool(check and check(st["value"]) and await eng.send_stage(st["action"], st["value"]))
            elif st["kind"] == "curtain":
                ok = await eng.send_stage("curtain", st["value"])
            if not ok:
                failed.append(i + 1)
        return {"ok": not failed, "failed_steps": failed}

    @router.get("/chat_games/moments.csv")
    async def chat_games_moments_csv(x_admin_token: Optional[str] = Header(None)):
        """Download the moments chat marked with !clip / !moment (stream time + note) as CSV."""
        _auth(x_admin_token)
        stamp = time.strftime("%Y%m%d-%H%M", time.localtime())
        return Response(
            content=_games().moments.csv(),
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="moments-{stamp}.csv"'},
        )

    @router.get("/alerts/kinds")
    async def alert_kinds(x_admin_token: Optional[str] = Header(None)):
        """Catalog of overlay alert kinds for the test tab."""
        _auth(x_admin_token)
        ov = (getattr(core_state, "config", None) or {}).get("overlay") or {}
        return {
            "kinds": kind_catalog(),
            "platforms": ["kick", "twitch", "youtube"],
            "default_duration_ms": int(ov.get("alert_duration_ms") or 6000),
            "overlay_url": "/overlay/alerts.html",
            "skins": list(SKINS),
        }

    @router.post("/alerts/test")
    async def fire_test_alert(
        body: AlertTestBody,
        x_admin_token: Optional[str] = Header(None),
    ):
        """Broadcast a test alert to every connected overlay (and the admin preview)."""
        _auth(x_admin_token)
        ov = (getattr(core_state, "config", None) or {}).get("overlay") or {}
        duration = body.duration_ms
        if duration is None:
            duration = int(ov.get("alert_duration_ms") or 6000)
        try:
            payload = build_alert(
                kind=body.kind,
                username=body.username,
                display_name=body.display_name,
                platform=body.platform,
                amount=body.amount,
                currency=body.currency or "",
                months=body.months,
                qty=body.qty,
                viewers=body.viewers,
                message=body.message,
                duration_ms=duration,
                is_test=True,
                item=body.item.strip()[:60],
            )
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        if body.read_aloud:
            payload["read_aloud"] = True

        fire = getattr(core_state, "fire_alert", None)
        if fire:
            await fire(payload)
        else:
            # Fallback: WS only (Core not fully wired)
            mgr = getattr(core_state, "ws_manager", None)
            if mgr:
                await mgr.broadcast({"type": "alert", "data": payload})
        return {"ok": True, "alert": payload}

    def _saved_message(settings: Dict[str, Any]) -> str:
        """The "Saved." line shown after an alerts / chat style save."""
        n = int(settings.get("placeholders_filled") or 0)
        extra = f" Filled in {n} template setting{'s' if n != 1 else ''} like {{font_size}} with Core's own." if n else ""
        return "Saved. The overlay picks it up within a few seconds." + extra

    @router.get("/alerts/style")
    async def get_alert_style(slot: str = "", x_admin_token: Optional[str] = Header(None)):
        """Live overlay skin + custom CSS (no restart). ``slot`` reads a saved extra stylesheet."""
        _auth(x_admin_token)
        settings = read_alert_settings()
        return {
            "skin": settings.get("skin") or "classic",
            "css_version": settings.get("css_version") or 0,
            "css": read_custom_css(slot=slot),
            "slot": slot,
            "css_slots": settings.get("css_slots") or {},
            "skins": list(SKINS),
            "options": settings.get("options") or {},
            "media": settings.get("media") or {},
            "sounds": settings.get("sounds") or {},
        }

    @router.put("/alerts/style")
    async def put_alert_style(
        body: AlertStyleBody,
        x_admin_token: Optional[str] = Header(None),
    ):
        """Write overlay/alerts-custom.css and/or skin. Overlay picks this up live."""
        _auth(x_admin_token)
        settings = read_alert_settings()
        if body.skin is not None:
            skin = (body.skin or "").strip().lower()
            if skin not in SKINS:
                raise HTTPException(400, f"Unknown skin '{body.skin}'. Valid: {', '.join(SKINS)}")
            settings = write_alert_settings(skin=skin)
        if body.options:
            settings = write_alert_settings(options=body.options)
        if body.css is not None:
            try:
                settings = write_custom_css(body.css, slot=body.slot)
            except ValueError as e:
                raise HTTPException(400, str(e)) from e
        return {
            "ok": True,
            "skin": settings.get("skin") or "classic",
            "css_version": settings.get("css_version") or 0,
            "css_slots": settings.get("css_slots") or {},
            "options": settings.get("options") or {},
            "message": _saved_message(settings),
        }

    # ------------------------------------------------------------------
    # Chat overlay look (same idea as the alerts: skin + custom CSS + options)
    # ------------------------------------------------------------------
    # (the /chat/style routes are further down, after the red flags)

    # ------------------------------------------------------------------
    # Chatter profile pictures (core/avatar_store.py): save on/off + hide list
    # ------------------------------------------------------------------

    def _avatars_info() -> Dict[str, Any]:
        """Pictures page data: save_local, hide list, how many are saved, Pillow installed (png)."""
        cfg = (getattr(core_state, "config", None) or {}).get("avatars") or {}
        store = getattr(core_state, "avatars", None)
        try:
            import PIL  # noqa: F401
            pillow = True
        except ImportError:
            pillow = False
        return {
            "save_local": bool(cfg.get("save_local", True)),
            "hide": [str(x) for x in (cfg.get("hide") or [])],
            "saved": len(store.known_users()) if store else 0,
            "png": pillow,
        }

    @router.get("/avatars")
    async def get_avatars(x_admin_token: Optional[str] = Header(None)):
        """Chatter picture settings (see _avatars_info)."""
        _auth(x_admin_token)
        return _avatars_info()

    @router.put("/avatars")
    async def put_avatars(body: Dict[str, Any] = Body(default={}), x_admin_token: Optional[str] = Header(None)):
        """Save ``avatars.save_local`` and/or ``avatars.hide`` (one name per entry). Merges config."""
        _auth(x_admin_token)
        cfg = load_config()
        section = dict(cfg.get("avatars") or {})
        if "save_local" in body:
            section["save_local"] = bool(body.get("save_local"))
        if "hide" in body:
            raw = body.get("hide")
            items = raw.splitlines() if isinstance(raw, str) else list(raw or [])
            out: List[str] = []
            for item in items:
                for part in str(item).split(","):
                    name = part.strip()[:80]
                    if name and name.lower() not in [o.lower() for o in out]:
                        out.append(name)
            section["hide"] = out[:1000]
        cfg["avatars"] = section
        save_config(cfg)
        core_state.config = cfg
        apply = getattr(core_state, "apply_avatar_settings", None)
        if apply is not None:
            await apply()
        return {"ok": True, **_avatars_info()}

    # ------------------------------------------------------------------
    # Red flags (core/red_flags.py): phrases + the flagged chatters (Chat history tab)
    # ------------------------------------------------------------------

    # These two re-read their settings from the live config on every call, so a save shows at once
    def _red_flags():
        rf = getattr(core_state, "red_flags", None)
        if rf is None:
            raise HTTPException(503, "Red flags not ready")
        rf.configure((getattr(core_state, "config", None) or {}).get("red_flags"))
        return rf

    def _chat_flags():
        cf = getattr(core_state, "chat_flags", None)
        if cf is None:
            raise HTTPException(503, "Chat flags not ready")
        cf.configure(((getattr(core_state, "config", None) or {}).get("red_flags") or {}).get("custom"))
        return cf

    async def _red_flags_info() -> Dict[str, Any]:
        """Everything the red flags page shows: settings, flagged people, custom flags, reactions."""
        rf = _red_flags()
        out = {**rf.info(), "flagged": await rf.list()}
        cf = getattr(core_state, "chat_flags", None)
        if cf is not None:
            cf = _chat_flags()
            known = {f.id for f in cf.flags}
            out["custom"] = cf.info()
            out["custom_flagged"] = [r for r in await cf.list() if r.get("flag") in known]
        # the reactions a flag can play (Reactions page)
        eng = getattr(core_state, "reactions", None)
        try:
            out["reactions"] = [{"id": e["id"], "label": e.get("label") or e["id"]}
                                for e in (eng.cfg["entries"] if eng is not None else [])]
        except Exception:
            out["reactions"] = []
        return out

    async def _hide_now(platform: str, uid: str, username: str, display: str) -> None:
        """Take a just-flagged chatter off every overlay now (StreamCore.hide_flagged)."""
        hide = getattr(core_state, "red_flag_hide", None)
        if hide is not None:
            await hide(platform, uid, username.lower(), display)

    @router.get("/red-flags")
    async def get_red_flags(x_admin_token: Optional[str] = Header(None)):
        """Red flags page data (see _red_flags_info)."""
        _auth(x_admin_token)
        return await _red_flags_info()

    @router.put("/red-flags")
    async def put_red_flags(body: Dict[str, Any] = Body(default={}), x_admin_token: Optional[str] = Header(None)):
        """Save ``red_flags.enabled`` / ``skip_mods`` / ``phrases`` (list or one per line). Merges config."""
        from core.red_flags import parse_phrases

        _auth(x_admin_token)
        cfg = load_config()
        section = dict(cfg.get("red_flags") or {})
        for key in ("enabled", "skip_mods"):
            if key in body:
                section[key] = bool(body.get(key))
        if "phrases" in body:
            section["phrases"] = parse_phrases(body.get("phrases"))
        gone: list[str] = []
        if "custom" in body:
            from core.chat_flags import normalize_custom

            if not isinstance(body.get("custom"), list):
                raise HTTPException(400, "custom must be a list of flags")
            before = {str(f.get("id") or "") for f in normalize_custom(section.get("custom") or [])}
            section["custom"] = normalize_custom(body.get("custom"))
            gone = sorted(before - {f["id"] for f in section["custom"]})
        cfg["red_flags"] = section
        save_config(cfg)
        core_state.config = cfg
        if gone and getattr(core_state, "chat_flags", None) is not None:
            await _chat_flags().forget(gone)     # a deleted flag's list goes with it
        return {"ok": True, **(await _red_flags_info())}

    @router.post("/red-flags/flag")
    async def flag_by_hand(body: Dict[str, Any] = Body(default={}), x_admin_token: Optional[str] = Header(None)):
        """Flag a name by hand: ``{"name": "someone", "platform": "kick"|""}`` (no platform = everywhere).
        From a person's page also ``platform_user_id`` (their account) and ``display_name``."""
        _auth(x_admin_token)
        name = str(body.get("name") or "").strip().lstrip("@")[:80]
        platform = str(body.get("platform") or "").strip().lower()
        uid = str(body.get("platform_user_id") or "").strip()[:120]
        if uid.startswith(NAME_ID_PREFIX):
            uid = ""
        display = str(body.get("display_name") or name).strip()[:80]
        if ":" in name and not platform:
            platform, name = (x.strip() for x in name.split(":", 1))
        if not name:
            raise HTTPException(400, "name required")
        if platform and platform not in ("kick", "twitch", "youtube"):
            raise HTTPException(400, "platform must be kick, twitch or youtube")
        if uid and not platform:
            raise HTTPException(400, "platform required with platform_user_id")
        flag_id = str(body.get("flag") or "").strip()
        if flag_id and flag_id != "red":
            # one of the custom flags: on its list from now on (its actions don't run)
            cf = _chat_flags()
            flag = cf.get(flag_id)
            if flag is None:
                raise HTTPException(404, "No such flag (save the flags first?)")
            await cf.flag(flag.id, platform, uid, name, display, source="manual")
            if flag.hide:
                await _red_flags().flag(platform, uid, name, display, source="flag:" + flag.id)
                await _hide_now(platform, uid, name, display)
            return {"ok": True, **(await _red_flags_info())}
        rf = _red_flags()
        await rf.flag(platform, uid, name, display, source="manual")
        await _hide_now(platform, uid, name, display)
        return {"ok": True, **(await _red_flags_info())}

    @router.post("/red-flags/check-past")
    async def check_past_chat(body: Dict[str, Any] = Body(default={}), x_admin_token: Optional[str] = Header(None)):
        """Run the saved phrases over the saved chat log. Flags nobody: returns who would be
        flagged (``people``), how many lines were read (``scanned``) and ``more`` when the
        list was cut short. ``{"flag": id}`` = one custom flag's phrases instead."""
        _auth(x_admin_token)
        flag_id = str((body or {}).get("flag") or "").strip()
        if flag_id and flag_id != "red":
            cf = _chat_flags()
            flag = cf.get(flag_id)
            if flag is None:
                raise HTTPException(404, "No such flag (save the flags first?)")
            if not flag.phrases:
                raise HTTPException(400, f"Add some phrases to {flag.name} first")
            return {"ok": True, "flag": flag.id, **(await cf.scan_past(flag.id))}
        rf = _red_flags()
        if not rf.phrases:
            raise HTTPException(400, "Add some red flag phrases first")
        return {"ok": True, **(await rf.scan_past())}

    @router.post("/red-flags/apply-past")
    async def apply_past_chat(body: Dict[str, Any] = Body(default={}), x_admin_token: Optional[str] = Header(None)):
        """Red-flag the chatters the streamer ticked after **Check past chat**:
        ``{"people": [{platform, platform_user_id, username, display_name, phrase, message}]}``."""
        _auth(x_admin_token)
        rf = _red_flags()
        people = body.get("people")
        if not isinstance(people, list) or not people:
            raise HTTPException(400, "people required")
        hide = getattr(core_state, "red_flag_hide", None)
        flag_id = str(body.get("flag") or "").strip()
        custom = None
        if flag_id and flag_id != "red":
            custom = _chat_flags().get(flag_id)
            if custom is None:
                raise HTTPException(404, "No such flag (save the flags first?)")
        flagged = 0
        for p in people[:1000]:
            if not isinstance(p, dict):
                continue
            platform = str(p.get("platform") or "").strip().lower()
            uid = str(p.get("platform_user_id") or "").strip()[:120]
            username = str(p.get("username") or "").strip()[:80]
            display = str(p.get("display_name") or username).strip()[:80]
            if platform not in ("kick", "twitch", "youtube") or not (uid or username):
                continue
            if custom is not None:
                await _chat_flags().flag(custom.id, platform, uid, username or display, display,
                                         phrase=str(p.get("phrase") or ""), message=str(p.get("message") or ""),
                                         source="past")
                flagged += 1
                if not custom.hide:
                    continue
            else:
                flagged += 1
            await rf.flag(platform, uid, username or display, display,
                          phrase=str(p.get("phrase") or ""), message=str(p.get("message") or ""),
                          source="past" if custom is None else "flag:" + custom.id)
            if hide is not None:
                await hide(platform, uid, username.lower(), display)
        return {"ok": True, "flagged_now": flagged, **(await _red_flags_info())}

    @router.delete("/red-flags/custom/{row_id}")
    async def unflag_custom(row_id: int, x_admin_token: Optional[str] = Header(None)):
        """Take someone off a custom flag's list (a red flag it gave them stays: unflag that too)."""
        _auth(x_admin_token)
        removed = await _chat_flags().unflag(row_id)
        if removed is None:
            raise HTTPException(404, "Not on that flag's list")
        return {"ok": True, "removed": removed, **(await _red_flags_info())}

    @router.post("/red-flags/custom/restore")
    async def restore_custom(body: Dict[str, Any] = Body(default={}), x_admin_token: Optional[str] = Header(None)):
        """Undo a custom-flag Unflag: put back the row the DELETE returned as ``removed``."""
        _auth(x_admin_token)
        row = body.get("removed") if isinstance(body.get("removed"), dict) else body
        cf = _chat_flags()
        flag = cf.get(str(row.get("flag") or ""))
        platform = str(row.get("platform") or "").strip().lower()
        uid = str(row.get("platform_user_id") or "").strip()[:120]
        username = str(row.get("username") or "").strip()[:80]
        display = str(row.get("display_name") or username).strip()[:80]
        if flag is None or platform not in ("", "kick", "twitch", "youtube") or not (uid or username):
            raise HTTPException(400, "Nothing to put back")
        source = str(row.get("source") or "manual").strip()[:40]
        await cf.flag(flag.id, platform, uid, username or display, display, phrase=str(row.get("phrase") or ""),
                      message=str(row.get("message") or ""), source=source)
        return {"ok": True, **(await _red_flags_info())}

    @router.delete("/red-flags/{flag_id}")
    async def unflag(flag_id: int, x_admin_token: Optional[str] = Header(None)):
        """Take someone off the list: their new chat shows again (lines already hidden stay hidden)."""
        _auth(x_admin_token)
        removed = await _red_flags().unflag(flag_id)
        if removed is None:
            raise HTTPException(404, "Not on the red-flag list")
        return {"ok": True, "removed": removed, **(await _red_flags_info())}

    @router.post("/red-flags/restore")
    async def restore_flag(body: Dict[str, Any] = Body(default={}), x_admin_token: Optional[str] = Header(None)):
        """Undo an Unflag: put back the row ``DELETE /red-flags/{id}`` returned as ``removed``."""
        _auth(x_admin_token)
        row = body.get("removed") if isinstance(body.get("removed"), dict) else body
        platform = str(row.get("platform") or "").strip().lower()
        uid = str(row.get("platform_user_id") or "").strip()[:120]
        username = str(row.get("username") or "").strip()[:80]
        display = str(row.get("display_name") or username).strip()[:80]
        source = str(row.get("source") or "manual").strip()[:40]
        if platform not in ("", "kick", "twitch", "youtube") or not (uid or username):
            raise HTTPException(400, "Nothing to put back")
        rf = _red_flags()
        await rf.flag(platform, uid, username or display, display, phrase=str(row.get("phrase") or ""),
                      message=str(row.get("message") or ""), source=source)
        hide = getattr(core_state, "red_flag_hide", None)
        if hide is not None:
            await hide(platform, uid, username.lower(), display)
        return {"ok": True, **(await _red_flags_info())}

    @router.get("/chat/style")
    async def get_chat_style(slot: str = "", x_admin_token: Optional[str] = Header(None)):
        """Chat overlay skin, custom CSS (``slot`` = a saved extra stylesheet), options, pictures, sounds."""
        _auth(x_admin_token)
        from core.chat_style import CHAT_STYLE

        settings = CHAT_STYLE.read_settings()
        return {
            "skin": settings["skin"],
            "css_version": settings["css_version"],
            "css": CHAT_STYLE.read_css(slot=slot),
            "slot": slot,
            "css_slots": settings["css_slots"],
            "skins": list(CHAT_STYLE.skins),
            "options": settings["options"],
            "media": settings["media"],
            "sounds": settings["sounds"],
        }

    @router.put("/chat/style")
    async def put_chat_style(body: ChatStyleBody, x_admin_token: Optional[str] = Header(None)):
        """Write overlay/chat-custom.css, the skin and/or options. The overlay picks it up live."""
        _auth(x_admin_token)
        from core.chat_style import CHAT_STYLE

        settings = CHAT_STYLE.read_settings()
        if body.skin is not None:
            skin = (body.skin or "").strip().lower()
            if skin not in CHAT_STYLE.skins:
                raise HTTPException(400, f"Unknown skin '{body.skin}'. Valid: {', '.join(CHAT_STYLE.skins)}")
            settings = CHAT_STYLE.write_settings(skin=skin)
        if body.options:
            settings = CHAT_STYLE.write_settings(options=body.options)
        if body.css is not None:
            try:
                settings = CHAT_STYLE.write_css(body.css, slot=body.slot)
            except ValueError as e:
                raise HTTPException(400, str(e)) from e
        return {
            "ok": True,
            "skin": settings["skin"],
            "css_version": settings["css_version"],
            "css_slots": settings["css_slots"],
            "options": settings["options"],
            "message": _saved_message(settings),
        }

    # ------------------------------------------------------------------
    # Overlay pictures and sounds (alerts, chat): uploaded as base64 JSON, stored by slot
    # ------------------------------------------------------------------

    def _overlay_style(name: str):
        """``alerts`` / ``chat`` -> its style store (core/alerts.py, core/chat_style.py), else 404."""
        from core.alerts import ALERT_STYLE
        from core.chat_style import CHAT_STYLE

        styles = {"alerts": ALERT_STYLE, "chat": CHAT_STYLE}
        style = styles.get((name or "").lower().strip())
        if style is None:
            raise HTTPException(404, f"Unknown overlay '{name}'")
        return style

    @router.delete("/overlay-css/{name}/{slot}")
    async def delete_overlay_css_slot(name: str, slot: str, x_admin_token: Optional[str] = Header(None)):
        """Remove one saved extra stylesheet (alerts or chat). The default one can't be deleted."""
        _auth(x_admin_token)
        style = _overlay_style(name)
        if not style.delete_css_slot(slot):
            raise HTTPException(404, f"No saved stylesheet called '{slot}'")
        return {"ok": True, "css_slots": style.list_css_slots()}

    def _assets_payload(style) -> Dict[str, Any]:
        """What an overlay's pictures / sounds panel shows."""
        from core.overlay_style import MAX_ASSET_BYTES

        media, sounds = style.list_assets()
        return {
            "media": media,
            "sounds": sounds,
            "image_slots": list(style.image_slots),
            "sound_slots": list(style.sound_slots),
            "picks": style.read_picks(),                # {image|sound: {slot: stored file name}}
            "allow_video": style.allow_video,
            "max_bytes": MAX_ASSET_BYTES,
        }

    @router.get("/overlays/{name}/assets")
    async def list_overlay_assets(name: str, x_admin_token: Optional[str] = Header(None)):
        """Pictures and sounds the alerts or chat overlay uses, slot by slot."""
        _auth(x_admin_token)
        return _assets_payload(_overlay_style(name))

    @router.post("/overlays/{name}/assets/{slot}")
    async def upload_overlay_asset(name: str, slot: str, body: Dict[str, Any] = Body(default={}),
                                   x_admin_token: Optional[str] = Header(None)):
        """{file, kind?}: use a stored file (Files tab) for the slot. Or {data, filename?}: the file
        as base64 (a data: URL is fine); it lands in the stored files and the slot uses it."""
        _auth(x_admin_token)
        style = _overlay_style(name)
        try:
            if body.get("file"):
                kind = str(body.get("kind") or "") or None
                url = style.pick(slot, str(body["file"]), kind=kind)
            else:
                url = style.save_asset_base64(slot, str(body.get("data") or ""), filename=str(body.get("filename") or ""))
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        style.write_settings(bump_css=True)       # nudges open overlays to re-read the list
        return {"ok": True, "url": url, **_assets_payload(style)}

    @router.delete("/overlays/{name}/assets/{slot}")
    async def delete_overlay_asset(name: str, slot: str, kind: Optional[str] = None,
                                   x_admin_token: Optional[str] = Header(None)):
        """?kind=image|sound picks which file when a slot has both (the alert kinds). The stored
        file stays in the Files tab; only the slot is emptied."""
        _auth(x_admin_token)
        style = _overlay_style(name)
        if not style.delete_asset(slot, kind=kind):
            raise HTTPException(404, "Nothing uploaded for that slot.")
        style.write_settings(bump_css=True)
        return {"ok": True, **_assets_payload(style)}

    # ------------------------------------------------------------------
    # Stored files (core/media_library.py): upload once, use in many places
    # ------------------------------------------------------------------

    def _media():
        """The stored files library (one copy of each upload, served at /media/<name>)."""
        from core.media_library import default_library

        return getattr(core_state, "media", None) or default_library()

    class _ReactionPictures:
        """Reactions whose object is "img:<stored file>" (config.yaml reactions entries).

        Same methods as the overlay style stores (media_refs / media_renamed / media_forgotten /
        write_settings), so the stored-files routes can treat all users of a file alike.
        """

        @staticmethod
        def _cfg() -> Dict[str, Any]:
            from core.reactions import normalize_config

            live = getattr(core_state, "config", None) or {}
            return normalize_config(live.get("reactions"))

        @staticmethod
        def _save(cfg: Dict[str, Any]) -> None:
            live = dict(getattr(core_state, "config", None) or load_config())
            live["reactions"] = cfg
            save_config(live)
            core_state.config = load_config()

        def media_refs(self) -> list:
            """Each reaction that throws a stored picture: {name, overlay, slot, kind}."""
            out = []
            for e in self._cfg().get("entries") or []:
                obj = str((e.get("params") or {}).get("object") or "").strip()
                if obj.lower().startswith("img:"):
                    out.append({"name": obj[4:].strip().lower(), "overlay": "reactions",
                                "slot": e.get("label") or e["id"], "kind": "image"})
            return out

        def _rewrite(self, old: str, new: Optional[str]) -> int:
            """Point reactions at ``new`` instead of ``old`` (None = drop the picture); saves if any changed."""
            cfg = self._cfg()
            n = 0
            for e in cfg.get("entries") or []:
                params = e.get("params") or {}
                obj = str(params.get("object") or "").strip()
                if obj.lower().startswith("img:") and obj[4:].strip().lower() == old:
                    if new is None:
                        params.pop("object", None)          # back to the effect's own default
                    else:
                        params["object"] = "img:" + new
                    e["params"] = params
                    n += 1
            if n:
                self._save(cfg)
            return n

        def media_renamed(self, old: str, new: str) -> int:
            """A stored file was renamed: follow it. Returns how many reactions changed."""
            return self._rewrite(old, new)

        def media_forgotten(self, name: str) -> int:
            """A stored file was deleted: empty the reactions that used it. Returns how many."""
            # a built-in (or older upload) of that name keeps img:<name> working: leave it alone
            imgs = getattr(getattr(core_state, "reactions", None), "images", None)
            if imgs is not None and (name in imgs._scan(imgs.builtin_dir, "built-in")
                                     or name in imgs._scan(imgs.custom_dir, "custom")):
                return 0
            return self._rewrite(name, None)

        def write_settings(self, **_kw) -> None:
            """Reactions look the picture up on every play; nothing to nudge."""

    class _PromoPictures:
        """Merch & sponsors promos with a stored picture (config.yaml promos.items[].picture,
        core/promos.py). Same methods as the other users of stored files."""

        def media_refs(self) -> list:
            """Each promo's picture: {name, overlay, slot, kind}."""
            board = getattr(core_state, "promos", None)
            return board.media_refs() if board is not None else []

        def _rewrite(self, old: str, new: Optional[str]) -> int:
            """Point promos at ``new`` instead of ``old`` (None = no picture); saves if any changed."""
            board = getattr(core_state, "promos", None)
            if board is None:
                return 0
            n = sum(1 for i in board.settings["items"] if i["picture"] == old)
            if n:
                live = dict(getattr(core_state, "config", None) or load_config())
                block = dict(board.settings)
                block["items"] = board.rename_picture(old, new)
                live["promos"] = block
                save_config(live)
                core_state.config = load_config()
                board.configure(core_state.config)
            return n

        def media_renamed(self, old: str, new: str) -> int:
            return self._rewrite(old, new)

        def media_forgotten(self, name: str) -> int:
            return self._rewrite(name, None)

        def write_settings(self, **_kw) -> None:
            """The promo overlay gets its picture url with each showing; nothing to nudge."""

    class _RoomsPictures:
        """Stream Rooms settings that hold stored picture names, comma-separated (ROOMS_PICTURE_KEYS:
        the Route 22 and Route 81 billboards, picked in admin/rooms-setup.js mediaPick). Known only while the game
        is connected (the values are the game's, kept in the reactions engine's rooms_settings).

        Same methods as the other users of stored files. A rename or a delete is sent to the game
        as a setting change; with the game closed nothing can follow, and the game then simply
        finds no picture by the old name.
        """

        @staticmethod
        def _names(text: Any) -> list:
            out: list = []
            for part in str(text or "").replace("\n", ",").split(","):
                n = part.strip().lower()
                n = n[6:].strip() if n.startswith("media:") else n
                if n and n not in out:
                    out.append(n)
            return out

        @staticmethod
        def _values() -> Dict[str, Any]:
            eng = getattr(core_state, "reactions", None)
            st = getattr(eng, "rooms_settings", None) or {}
            return st.get("values") or {}

        def media_refs(self) -> list:
            """Each picked picture: {name, overlay, slot, kind}."""
            vals = self._values()
            return [{"name": n, "overlay": "Stream Rooms", "slot": label, "kind": "image"}
                    for key, label in ROOMS_PICTURE_KEYS.items() for n in self._names(vals.get(key))]

        def _rewrite(self, old: str, new: Optional[str]) -> int:
            """Swap ``old`` for ``new`` (None = take it out) in every list; tells the game. Returns how many lists changed."""
            import asyncio

            eng = getattr(core_state, "reactions", None)
            vals = self._values()
            n = 0
            for key in ROOMS_PICTURE_KEYS:
                names = self._names(vals.get(key))
                if old not in names:
                    continue
                kept = [new if x == old else x for x in names if new is not None or x != old]
                text = ", ".join(kept)
                try:        # (the stored-files routes are async, so a loop is running)
                    asyncio.get_running_loop().create_task(eng.send_rooms_setting(key, text))
                except RuntimeError:
                    continue
                vals[key] = text       # at once, so the answer's "Used by" is already right
                n += 1
            return n

        def media_renamed(self, old: str, new: str) -> int:
            return self._rewrite(old, new)

        def media_forgotten(self, name: str) -> int:
            return self._rewrite(name, None)

        def write_settings(self, **_kw) -> None:
            """Stream Rooms fetches its pictures again when the room is loaded; nothing to nudge."""

    def _media_users():
        """Everything that points at stored files: alerts and chat overlay slots, audience looks,
        reactions, Stream Rooms picture lists."""
        from core.alerts import ALERT_STYLE
        from core.chat_style import CHAT_STYLE

        users: list = [ALERT_STYLE, CHAT_STYLE, _looks()]
        if getattr(core_state, "reactions", None) is not None:
            users.append(_ReactionPictures())
            users.append(_RoomsPictures())
        if getattr(core_state, "promos", None) is not None:
            users.append(_PromoPictures())
        return users

    def _media_payload() -> Dict[str, Any]:
        """Stored files page data: each file with where it is used, plus the size limits."""
        from core.media_library import MAX_BYTES, MAX_FILES, MAX_VIDEO_BYTES

        used: Dict[str, list] = {}
        for user in _media_users():
            for ref in user.media_refs():
                used.setdefault(ref["name"], []).append({k: ref[k] for k in ("overlay", "slot", "kind")})
        files = []
        for entry in sorted(_media().list(), key=lambda e: e["name"]):
            files.append({**entry, "used_by": used.get(entry["name"], [])})
        return {"files": files, "max_bytes": MAX_BYTES, "max_video_bytes": MAX_VIDEO_BYTES, "max_files": MAX_FILES}

    def _media_touched(name: str) -> None:
        """Open overlays that use the file re-read their list (new version / name / gone)."""
        for user in _media_users():
            if any(ref["name"] == name for ref in user.media_refs()):
                user.write_settings(bump_css=True)

    @router.get("/media")
    async def list_media(x_admin_token: Optional[str] = Header(None)):
        """Stored files page data (see _media_payload)."""
        _auth(x_admin_token)
        return _media_payload()

    @router.post("/media")
    async def upload_media(body: Dict[str, Any] = Body(default={}), x_admin_token: Optional[str] = Header(None)):
        """{data, name?, filename?}: the file as base64. An identical file already stored is reused."""
        _auth(x_admin_token)
        from core.media_library import clean_name, name_from_filename

        try:
            entry, reused = _media().save_base64(str(body.get("data") or ""),
                                                 clean_name(str(body.get("name") or ""))
                                                 or name_from_filename(str(body.get("filename") or "")))
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return {"ok": True, "file": entry, "reused": reused, **_media_payload()}

    @router.put("/media/{file_name}")
    async def change_media(file_name: str, body: Dict[str, Any] = Body(default={}),
                           x_admin_token: Optional[str] = Header(None)):
        """{data}: replace the file's content (every place using it shows the new one).
        {name}: rename it (every place using it follows)."""
        _auth(x_admin_token)
        from core.media_library import decode_base64

        lib = _media()
        if lib.get(file_name) is None:
            raise HTTPException(404, "No stored file by that name.")
        try:
            if body.get("data"):
                entry = lib.replace(file_name, decode_base64(str(body["data"])))
                _media_touched(entry["name"])
            elif body.get("name") is not None:
                entry = lib.rename(file_name, str(body["name"]))
                if entry["name"] != file_name:
                    for user in _media_users():
                        if user.media_renamed(file_name, entry["name"]):
                            user.write_settings(bump_css=True)
            else:
                raise ValueError("Send a new file (data) or a new name.")
        except KeyError as e:
            raise HTTPException(404, "No stored file by that name.") from e
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return {"ok": True, "file": entry, **_media_payload()}

    @router.delete("/media/{file_name}")
    async def delete_media(file_name: str, x_admin_token: Optional[str] = Header(None)):
        """Delete a stored file; the places that used it are emptied."""
        _auth(x_admin_token)
        lib = _media()
        entry = lib.get(file_name)
        if entry is None:
            raise HTTPException(404, "No stored file by that name.")
        emptied = 0
        for user in _media_users():
            n = user.media_forgotten(entry["name"])
            if n:
                emptied += n
                user.write_settings(bump_css=True)
        lib.delete(entry["name"])
        return {"ok": True, "emptied": emptied, **_media_payload()}

    # ------------------------------------------------------------------
    # Audience looks: Stream Rooms' bubbles and silhouettes (core/audience_looks.py)
    # ------------------------------------------------------------------

    def _looks():
        """The audience looks store (data/audience_looks.json); main.py sets it up with on_change."""
        from core.audience_looks import default_looks

        return getattr(core_state, "audience_looks", None) or default_looks()

    @router.get("/audience-looks")
    async def get_audience_looks(x_admin_token: Optional[str] = Header(None)):
        """Audience looks page data: the looks plus each picture's url (AudienceLooks.payload)."""
        _auth(x_admin_token)
        return _looks().payload()

    @router.put("/audience-looks")
    async def put_audience_looks(body: Dict[str, Any] = Body(default={}), x_admin_token: Optional[str] = Header(None)):
        """Save the whole looks dict (the page sends it after each change); Stream Rooms gets it at once."""
        _auth(x_admin_token)
        try:
            return {"ok": True, **_looks().save(body)}
        except ValueError as e:
            raise HTTPException(400, str(e)) from e

    # ------------------------------------------------------------------
    # Chat widgets: StreamElements / Streamlabs code widgets (core/widget_store.py)
    # ------------------------------------------------------------------

    def _widgets():
        """The chat widget store (core/widget_store.py)."""
        from core.widget_store import default_store

        return getattr(core_state, "widgets", None) or default_store()

    def _widgets_payload() -> Dict[str, Any]:
        """Chat widgets page data: every widget (without its code)."""
        return {"widgets": _widgets().list()}

    @router.get("/widgets")
    async def list_widgets(x_admin_token: Optional[str] = Header(None)):
        """Chat widgets page data."""
        _auth(x_admin_token)
        return _widgets_payload()

    @router.post("/widgets")
    async def add_widget(body: Dict[str, Any] = Body(default={}), x_admin_token: Optional[str] = Header(None)):
        """{zip (base64), filename?} or {html, css, js, fields, data}; plus name? and platform?
        ("streamelements" / "streamlabs", guessed from the code when left out)."""
        _auth(x_admin_token)
        store = _widgets()
        name = str(body.get("name") or "")
        platform = str(body.get("platform") or "")
        try:
            if body.get("zip"):
                w = store.add_zip_base64(str(body["zip"]), name=name, filename=str(body.get("filename") or ""),
                                         platform=platform)
            else:
                w = store.add({p: body.get(p) for p in ("html", "css", "js", "fields", "data")},
                              name=name, platform=platform)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return {"ok": True, "widget": w, **_widgets_payload()}

    @router.get("/widgets/{name}")
    async def get_widget(name: str, x_admin_token: Optional[str] = Header(None)):
        """One widget with its code (html / css / js / fields / data) for the editor."""
        _auth(x_admin_token)
        w = _widgets().get(name, with_code=True)
        if w is None:
            raise HTTPException(404, "No widget by that name.")
        return w

    @router.put("/widgets/{name}")
    async def change_widget(name: str, body: Dict[str, Any] = Body(default={}),
                            x_admin_token: Optional[str] = Header(None)):
        """{values}: the settings; {code: {html, css, js, fields, data}}: new code;
        {platform}; {name}: rename (the overlay address changes with it)."""
        _auth(x_admin_token)
        store = _widgets()
        try:
            code = body.get("code") if isinstance(body.get("code"), dict) else None
            values = body.get("values") if "values" in body else None
            w = store.update(name, parts=code, values=values, platform=str(body.get("platform") or ""))
            if body.get("name") is not None and str(body["name"]).strip():
                w = store.rename(w["name"], str(body["name"]))
        except KeyError as e:
            raise HTTPException(404, "No widget by that name.") from e
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return {"ok": True, "widget": w, **_widgets_payload()}

    @router.post("/widgets/{name}/button")
    async def widget_button(name: str, body: Dict[str, Any] = Body(default={}),
                            x_admin_token: Optional[str] = Header(None)):
        """{field}: press one of the widget's "button" settings (often its own test messages);
        open copies of the widget get StreamElements' widget-button event."""
        _auth(x_admin_token)
        w = _widgets().get(name)
        if w is None:
            raise HTTPException(404, "No widget by that name.")
        field = str(body.get("field") or "")
        spec = w["fields"].get(field)
        if not isinstance(spec, dict) or spec.get("type") != "button":
            raise HTTPException(400, "That widget has no button by that name.")
        mgr = getattr(core_state, "ws_manager", None)
        if mgr is not None:
            await mgr.broadcast({"type": "widget_button",
                                 "data": {"name": w["name"], "field": field, "value": spec.get("value", "")}})
        return {"ok": True}

    @router.delete("/widgets/{name}")
    async def delete_widget(name: str, x_admin_token: Optional[str] = Header(None)):
        """Delete a chat widget (its overlay address stops working)."""
        _auth(x_admin_token)
        if not _widgets().delete(name):
            raise HTTPException(404, "No widget by that name.")
        return {"ok": True, **_widgets_payload()}

    # ------------------------------------------------------------------
    # Integrations test bench (per-game command / metrics / overlay)
    # ------------------------------------------------------------------

    @router.get("/integrations")
    async def list_integrations(x_admin_token: Optional[str] = Header(None)):
        """
        Catalog for the Integrations tab: running games, commands by group,
        health, and overlay URLs so the UI can build sub-panels.
        """
        _auth(x_admin_token)
        cfg = getattr(core_state, "config", None) or load_config()
        router = core_state.router
        games_live = list((core_state.games or {}).keys())
        groups = sorted(router.enabled_groups) if router else ["core"]
        prefix = (cfg.get("core") or {}).get("command_prefix", "!")
        port = int((cfg.get("core") or {}).get("port", 3850))
        host = (cfg.get("core") or {}).get("host", "127.0.0.1")
        base = f"http://{host}:{port}"

        # Commands grouped for sub-panels
        by_group: Dict[str, list] = {}
        if router:
            seen = set()
            for cmd in router.commands.values():
                if cmd.name in seen:
                    continue
                seen.add(cmd.name)
                g = (cmd.group or "core").lower()
                by_group.setdefault(g, []).append({
                    "name": cmd.name,
                    "aliases": list(cmd.aliases or []),
                    "permission": cmd.permission.value if cmd.permission else "public",
                    "description": cmd.description or "",
                    "args": list(cmd.args or []),
                    "examples": list(cmd.examples or []),
                    "template": cmd.template or "",
                    "special": cmd.special,
                    "handler": cmd.handler or "game",
                    "enabled": bool(cmd.enabled),
                    "cost": int(cmd.cost or 0),
                })
            for g in by_group:
                by_group[g].sort(key=lambda c: c["name"])

        # Installed game plugins (configured even if not running) + any live extras
        rows = {row["id"]: row for row in _plugin_rows(cfg, base)}
        known = list(rows)
        for g in games_live:
            if g not in known:
                known.append(g)

        game_panels = []
        for name in known:
            section = cfg.get(name) or {}
            row = rows.get(name) or {}
            running = name in games_live
            health = False
            health_detail = row.get("error") or "not running"
            game_obj = (core_state.games or {}).get(name)
            if game_obj:
                try:
                    health = bool(await game_obj.health())
                    health_detail = "ok" if health else "unreachable"
                except Exception as e:
                    health = False
                    health_detail = str(e)

            game_panels.append({
                "id": name,
                "label": row.get("name") or name.replace("_", " ").title(),
                "configured_enabled": bool(section.get("enabled")),
                "running": running,
                "health": health,
                "health_detail": health_detail,
                "player_name": section.get("player_name") or section.get("player") or "",
                "bridge_url": section.get("bridge_url", ""),
                "client_mod_url": section.get("client_mod_url", ""),
                "server_mod_url": section.get("server_mod_url", ""),
                "command_group": name,
                "commands": by_group.get(name, []),
                "overlays": row.get("overlays") or [],
            })

        core_commands = by_group.get("core", []) + by_group.get("points", [])
        shared_overlays = [
            {
                "name": "Chat overlay",
                "url": f"{base}/overlay/chat.html",
                "notes": "Transparent Webpage — live chat + emotes",
            },
            {
                "name": "Alerts overlay",
                "url": f"{base}/overlay/alerts.html",
                "notes": "Transparent Webpage — use Alert test tab for presets",
            },
        ]

        return {
            "ok": True,
            "prefix": prefix,
            "command_groups_active": groups,
            "games": game_panels,
            "core_commands": core_commands,
            "shared_overlays": shared_overlays,
            "platforms": ["kick", "twitch", "youtube"],
        }

    @router.post("/commands/test")
    async def test_command(
        body: CommandTestBody,
        x_admin_token: Optional[str] = Header(None),
    ):
        """
        Run a chat command through the real CommandRouter.

        dry_run=true (default): parse + permission + template only.
        dry_run=false: execute against the live game integration (Minecraft mods, etc.).
        """
        _auth(x_admin_token)
        fn = getattr(core_state, "test_command", None)
        if not fn:
            raise HTTPException(503, "Core test_command not wired — restart Stream Core")
        msg = (body.message or "").strip()
        if not msg:
            raise HTTPException(400, "message is required")
        try:
            return await fn(
                msg,
                username=body.username or "TestAdmin",
                display_name=body.display_name or "",
                platform=body.platform or "kick",
                is_mod=bool(body.is_mod),
                is_admin=bool(body.is_admin),
                is_subscriber=bool(body.is_subscriber),
                dry_run=bool(body.dry_run),
            )
        except Exception as e:
            log.exception("commands/test failed")
            raise HTTPException(500, str(e)) from e

    @router.post("/games/{game_id}/metrics-test")
    async def test_game_metrics(
        game_id: str,
        body: MetricsTestBody,
        x_admin_token: Optional[str] = Header(None),
    ):
        """
        Push synthetic metrics (viewers / CPM / power level) to game integrations
        and connected overlays. game_id is recorded for the UI; metrics fan out
        to every running game the same way live chat does.
        """
        _auth(x_admin_token)
        fn = getattr(core_state, "test_metrics", None)
        if not fn:
            raise HTTPException(503, "Core test_metrics not wired — restart Stream Core")
        try:
            result = await fn(
                viewers=body.viewers,
                cpm=body.cpm,
                command_rate=body.command_rate,
                power_level=body.power_level,
            )
            result["requested_game"] = (game_id or "").lower().strip()
            return result
        except Exception as e:
            log.exception("metrics-test failed")
            raise HTTPException(500, str(e)) from e

    @router.get("/games/{game_id}/health")
    async def game_health(
        game_id: str,
        x_admin_token: Optional[str] = Header(None),
    ):
        """Ping a single game integration's health endpoint."""
        _auth(x_admin_token)
        gid = (game_id or "").lower().strip()
        game = (core_state.games or {}).get(gid)
        if not game:
            return {
                "ok": False,
                "game": gid,
                "running": False,
                "health": False,
                "detail": "integration not running (enable in config and restart)",
            }
        try:
            healthy = bool(await game.health())
            return {
                "ok": True,
                "game": gid,
                "running": True,
                "health": healthy,
                "detail": "ok" if healthy else "unreachable",
            }
        except Exception as e:
            return {
                "ok": False,
                "game": gid,
                "running": True,
                "health": False,
                "detail": str(e),
            }

    # ------------------------------------------------------------------
    # Chat credits
    # ------------------------------------------------------------------

    def _credits():
        eng = getattr(core_state, "credits", None)
        if not eng:
            raise HTTPException(503, "Credits engine not ready")
        return eng

    async def _credits_broadcast(eng):
        """Send theme, play state and roster to the open credits overlays after any change."""
        mgr = getattr(core_state, "ws_manager", None)
        if not mgr:
            return
        await mgr.broadcast({"type": "credits_theme", "data": eng.theme})
        await mgr.broadcast({"type": "credits_play", "data": eng.public_play()})
        await mgr.broadcast({"type": "credits_roster", "data": eng.snapshot()})

    def _persist_credits_look(eng):
        """Write credits.enabled and the theme into config.yaml (merged into the live config)."""
        cfg = getattr(core_state, "config", None) or load_config()
        section = dict(cfg.get("credits") or {})
        section["enabled"] = eng.enabled
        section.update(eng.theme)
        cfg["credits"] = section
        core_state.config = cfg
        save_config(cfg)

    @router.get("/credits")
    async def credits_status(x_admin_token: Optional[str] = Header(None)):
        """Credits page data: on/off, theme, play state, roster and the cast (jobs) settings."""
        _auth(x_admin_token)
        eng = _credits()
        return {
            "ok": True,
            "enabled": eng.enabled,
            "theme": eng.theme,
            "play": eng.public_play(),
            "roster": eng.snapshot(),
            "overlay": "/overlay/credits.html",
            "cast": {
                "styles": eng.cast.list_styles(),
                "style_id": eng.cast.style_id,
                "style": eng.cast.get_style(),
                "overrides": list(eng.cast.overrides.values()),
                "command_permission": eng.command_permission,
                "job_max": 50,
            },
        }

    @router.get("/credits/roster.csv")
    async def credits_roster_csv(x_admin_token: Optional[str] = Header(None)):
        """Download everyone in the credits as CSV."""
        _auth(x_admin_token)
        eng = _credits()
        stamp = time.strftime("%Y%m%d-%H%M", time.localtime())
        return Response(
            content=eng.roster_csv(),
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="chatters-{stamp}.csv"'},
        )

    # Credits list: everyone in the roll with a tick box (On stream → Credits list)
    def _credits_list_filters(status, platforms, role, q, sort) -> Dict[str, Any]:
        return {"status": status, "platforms": platforms, "role": role, "q": q, "sort": sort}

    def _avatar_lookup():
        """(platform, lower login or name) → local picture link, built once per request."""
        store = getattr(core_state, "avatars", None)
        if not store or not hasattr(store, "known_users"):
            return {}
        out: Dict[tuple, str] = {}
        try:
            for u in store.known_users():
                url = store.local_url(u["platform"], u["id"])
                if not url:
                    continue
                for n in (u.get("login"), u.get("name")):
                    n = str(n or "").lstrip("@").lower()
                    if n and not store.is_hidden(u["platform"], n):
                        out.setdefault((u["platform"], n), url)
        except Exception:
            log.exception("credits list avatar lookup failed")
        return out

    @router.get("/credits/checklist")
    async def credits_checklist(  # Credits list page: filtered rows with pictures and tick state
        status: str = "open", platforms: str = "", role: str = "", q: str = "", sort: str = "first_seen",
        limit: int = Query(500, ge=1, le=2000),
        x_admin_token: Optional[str] = Header(None),
    ):
        _auth(x_admin_token)
        eng = _credits()
        rows = eng.checklist(_credits_list_filters(status, platforms, role, q, sort))
        pics = _avatar_lookup() if rows else {}
        shown = rows[:limit]
        for r in shown:
            r["avatar_url"] = (pics.get((r["platform"], r["username"].lower()))
                               or pics.get((r["platform"], (r["display_name"] or "").lower())) or "")
        return {
            "ok": True,
            "enabled": eng.enabled,
            "rows": shown,
            "total": len(rows),
            "count": len(eng.chatters),
            "unticked": eng.unticked(),
        }

    @router.post("/credits/checklist/tick")
    async def credits_checklist_tick(body: Dict[str, Any] = Body(default={}), x_admin_token: Optional[str] = Header(None)):
        """``{"keys": ["twitch:bob"], "done": true}``, or ``{"filters": {...}, "done": true}`` for
        every chatter the filters match ("Tick all shown")."""
        _auth(x_admin_token)
        eng = _credits()
        done = bool(body.get("done", True))
        if isinstance(body.get("filters"), dict):
            keys = [r["key"] for r in eng.checklist(dict(body["filters"]))]
        else:
            keys = [str(k) for k in body.get("keys") or [] if k] if isinstance(body.get("keys"), list) else []
        n = eng.tick(keys, done)
        return {"ok": True, "changed": n, "unticked": eng.unticked()}

    @router.get("/credits/checklist.csv")
    async def credits_checklist_csv(  # the Credits list as CSV, same filters
        status: str = "all", platforms: str = "", role: str = "", q: str = "", sort: str = "first_seen",
        x_admin_token: Optional[str] = Header(None),
    ):
        _auth(x_admin_token)
        eng = _credits()
        stamp = time.strftime("%Y%m%d-%H%M", time.localtime())
        return Response(
            content=eng.checklist_csv(_credits_list_filters(status, platforms, role, q, sort)),
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="credits-list-{stamp}.csv"'},
        )

    @router.put("/credits/enabled")
    async def credits_enable(
        body: CreditsEnableBody,
        x_admin_token: Optional[str] = Header(None),
    ):
        """Credits on/off (owned by the Credits page; PUT /config keeps this value)."""
        _auth(x_admin_token)
        eng = _credits()
        eng.enabled = bool(body.enabled)
        _persist_credits_look(eng)
        apply = getattr(core_state, "apply_credits", None)
        if callable(apply):
            apply()
        await _credits_broadcast(eng)
        return {"ok": True, "enabled": eng.enabled, "count": len(eng.chatters)}

    @router.put("/credits/theme")
    async def credits_theme(
        body: Dict[str, Any],
        x_admin_token: Optional[str] = Header(None),
    ):
        """Change the credits look; ``persist: false`` only previews it on the overlay."""
        _auth(x_admin_token)
        eng = _credits()
        persist = bool(body.pop("persist", True))
        eng.apply_theme(body)
        if persist:
            _persist_credits_look(eng)
        await _credits_broadcast(eng)
        return eng.theme

    @router.post("/credits/play")
    async def credits_play(
        body: CreditsPlayBody,
        x_admin_token: Optional[str] = Header(None),
    ):
        """Start / stop / freeze / restart the credits roll on the overlay."""
        _auth(x_admin_token)
        eng = _credits()
        payload = body.model_dump() if hasattr(body, "model_dump") else body.dict()
        public = dict(eng.set_play(payload))
        await _credits_broadcast(eng)
        # (model_dump is pydantic 2, dict() pydantic 1)
        # Rolling still works (seeded or earlier names), but say plainly that nobody new is collected
        public["credits_enabled"] = bool(eng.enabled)
        if not eng.enabled:
            public["warning"] = "Credits are off: nobody is being collected. Turn them on on the Credits page."
        return public

    @router.post("/credits/reset")
    async def credits_reset(x_admin_token: Optional[str] = Header(None)):
        """Empty the credits roster."""
        _auth(x_admin_token)
        eng = _credits()
        eng.reset()
        await _credits_broadcast(eng)
        return {"ok": True, "count": 0}

    @router.post("/credits/seed")
    async def credits_seed(
        body: CreditsSeedBody,
        x_admin_token: Optional[str] = Header(None),
    ):
        """Add one name to the credits as if they had chatted (works while credits are off)."""
        _auth(x_admin_token)
        eng = _credits()
        name = (body.username or body.display_name or "").strip()
        if not name:
            raise HTTPException(400, "username required")
        try:
            plat = Platform(body.platform.lower())
        except ValueError:
            plat = Platform.TWITCH
        event = ChatEvent(
            platform=plat,
            user=ChatUser(
                platform=plat,
                id=name,
                username=name,
                display_name=body.display_name or name,
                is_mod=body.is_mod,
            ),
            message=body.message or "(seed)",
        )
        eng.ingest(event, force=True)
        await _credits_broadcast(eng)
        return {"ok": True, "count": len(eng.chatters)}

    @router.put("/credits/cast/style")
    async def credits_cast_style(
        body: Dict[str, Any] = Body(default={}),
        x_admin_token: Optional[str] = Header(None),
    ):
        """Pick the credits cast style (``style_id``); saved into config.yaml."""
        _auth(x_admin_token)
        eng = _credits()
        sid = eng.cast.set_style(str(body.get("style_id") or body.get("id") or "names"))
        eng.theme["style_id"] = sid
        eng.theme["style"] = eng.cast.get_style().get("style") or "names"
        _persist_credits_look(eng)
        await _credits_broadcast(eng)
        return {"ok": True, "style_id": sid, "style": eng.cast.get_style()}

    @router.put("/credits/cast/file")
    async def credits_cast_file(
        body: Dict[str, Any] = Body(default={}),
        x_admin_token: Optional[str] = Header(None),
    ):
        """Save a cast style file (core/cast.py)."""
        _auth(x_admin_token)
        eng = _credits()
        try:
            saved = eng.cast.save_style(body)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"ok": True, "style": saved, "styles": eng.cast.list_styles()}

    @router.post("/credits/cast/pin")
    async def credits_cast_pin(
        body: Dict[str, Any] = Body(default={}),
        x_admin_token: Optional[str] = Header(None),
    ):
        """Give a chatter a fixed job in the credits (``{username, platform, job}``), or ``clear`` it."""
        _auth(x_admin_token)
        eng = _credits()
        name = str(body.get("username") or "").strip().lstrip("@")
        plat = str(body.get("platform") or "twitch").lower()
        if body.get("clear") or str(body.get("job") or "").lower() == "clear":
            eng.cast.unpin(plat, name)
        else:
            try:
                eng.cast.pin(plat, name, body.get("job") or "", set_by="admin")
            except ValueError as e:
                raise HTTPException(400, str(e))
        await _credits_broadcast(eng)
        return {"ok": True, "overrides": list(eng.cast.overrides.values())}

    @router.put("/credits/command-permission")
    async def credits_cmd_perm(
        body: Dict[str, Any] = Body(default={}),
        x_admin_token: Optional[str] = Header(None),
    ):
        """Who may use the chat credit command: public / mod / admin (anything else = mod)."""
        _auth(x_admin_token)
        eng = _credits()
        perm = str(body.get("command_permission") or "mod").lower()
        if perm not in ("public", "mod", "admin"):
            perm = "mod"
        eng.command_permission = perm
        cfg = getattr(core_state, "config", None) or load_config()
        section = dict(cfg.get("credits") or {})
        section["command_permission"] = perm
        cfg["credits"] = section
        core_state.config = cfg
        save_config(cfg)
        return {"ok": True, "command_permission": perm}

    # ------------------------------------------------------------------
    # Game plugins (plugins/<id>/plugin.json)
    # ------------------------------------------------------------------

    @router.get("/plugins")
    async def list_plugins(x_admin_token: Optional[str] = Header(None)):
        """Installed game plugins: manifest, settings fields, current values, running, errors."""
        _auth(x_admin_token)
        cfg = getattr(core_state, "config", None) or load_config()
        return {
            "plugins": _plugin_rows(cfg, _core_base(cfg)),
            "folder": str(plugin_manifest.plugins_dir()),
            "api_version": plugin_manifest.PLUGIN_API_VERSION,
        }

    @router.put("/plugins/{plugin_id}/settings")
    async def save_plugin_settings(
        plugin_id: str,
        body: Dict[str, Any] = Body(default={}),
        x_admin_token: Optional[str] = Header(None),
    ):
        """
        Save one plugin's settings into config.yaml (merged, nothing else touched).
        Body: {"values": {"<key or dotted.key>": value, ...}}. Keys must be fields from the
        plugin's manifest (settings / market) or "enabled". Market fields apply live; the rest
        (addresses, passwords, on/off) need a Core restart, which the answer says.
        """
        _auth(x_admin_token)
        m = plugin_manifest.find(plugin_id)
        if m is None:
            raise HTTPException(404, f"No game plugin '{plugin_id}' installed")
        values = body.get("values")
        if not isinstance(values, dict):
            raise HTTPException(400, "values object required")
        fields = {str(f["key"]): ("settings", f) for f in m.get("settings") or []}
        fields.update({str(f["key"]): ("market", f) for f in (m.get("market") or {}).get("fields") or []})
        fields.setdefault("enabled", ("settings", {"key": "enabled", "type": "checkbox"}))
        cfg = getattr(core_state, "config", None) or load_config()
        section = copy.deepcopy(dict(cfg.get(plugin_id) or {}))
        restart = False
        for key, raw in values.items():
            spec = fields.get(str(key))
            if spec is None:
                raise HTTPException(400, f"'{key}' is not a setting of {m.name}")
            where, field = spec
            try:
                value = coerce_plugin_field(field, raw)
            except ValueError as exc:
                raise HTTPException(400, f"{field.get('label') or key}: {exc}") from exc
            if value is _SKIP:
                continue
            if _get_path(section, str(key)) != value and where == "settings":
                restart = True
            _set_path(section, str(key), value)
        cfg = dict(cfg)
        cfg[plugin_id] = section
        core_state.config = cfg
        save_config(cfg)
        _plugins_follow(cfg)
        return {"ok": True, "values": section, "restart_needed": restart}

    return router
