"""
What a game plugin is, and what Core hands it.

A game plugin can be:
  - a Python class in ``plugins/<id>/`` that subclasses ``BasePlugin`` (Minecraft, OpenTTD ...)
  - manifest-only (``"kind": "http"``): Core's ``HttpPlugin`` talks to the game's own bridge
    program over HTTP, no Python needed (Granvir)

Core calls start / stop / execute / on_metrics / health like it always did. Everything
below "optional hooks" is looked up with hasattr, so a plugin only writes what it needs.
"""

# The public contract for plugins is written up in docs/PLUGINS.md; a new hook added here
# must be described there too (plugins live in the flavr-game-plugins repo).
from __future__ import annotations

import abc
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional
from urllib.parse import urljoin

import httpx

from core.models import ChatReply, ExecuteRequest, MetricsSnapshot

log = logging.getLogger("core.plugin_api")


@dataclass
class PluginContext:
    """Core services handed to a plugin. Anything may be None in tests."""

    id: str
    folder: Path
    root: Path                                   # fridge-stream-core/
    data_dir: Path                               # data/plugins/<id>/ (created on first use)
    get_config: Callable[[], dict] = field(default=lambda: {})
    market: Any = None                           # always None now; the market is a plugin: ctx.service("market")
    store: Any = None                            # core.store.Store: points, get_or_create_user, pay_dividend
    bus: Any = None                              # core.event_bus.EventBus
    broadcast: Optional[Callable[[dict], Awaitable[None]]] = None   # WebSocket fan-out to overlays
    plugins: Any = None                          # core.plugins.PluginDirectory: other plugins + services
    _db: Any = field(default=None, init=False, repr=False)

    @property
    def config(self) -> dict:
        """Core's live config as a dict (never None)."""
        return self.get_config() or {}

    @property
    def db(self):
        """This plugin's own SQLite file, data/plugins/<id>/<id>.db (core.plugin_db.PluginDB)."""
        if self._db is None:
            from core.plugin_db import PluginDB
            self._db = PluginDB(self.data_dir / f"{self.id}.db")
        return self._db

    def service(self, name: str) -> Any:
        """What the running plugin that "provides" name hands out (None when none is running)."""
        return self.plugins.service(name) if self.plugins is not None else None

    def require_admin(self, token: Optional[str]) -> None:
        """For a plugin's own routes: 401 unless token is Core's admin token (what the dashboard sends)."""
        from fastapi import HTTPException
        from core.local_guard import resolve_admin_token, token_matches
        if not token_matches(token, resolve_admin_token(self.config, self.root)):
            raise HTTPException(401, "Invalid or missing X-Admin-Token")

    def require_game(self, request) -> None:
        """For routes only a game or bridge program may call (they can spend or mint points):
        403 for anything a web browser sends, and from another device without the admin token."""
        from fastapi import HTTPException
        from core.local_guard import game_caller_problem, resolve_admin_token
        token = request.headers.get("x-admin-token") or request.query_params.get("token")
        problem = game_caller_problem(
            request.headers, request.client.host if request.client else None, token,
            lambda: resolve_admin_token(self.config, self.root, create=False),
        )
        if problem:
            log.warning("Refused %s from %s (origin=%s): %s", request.url.path,
                        request.client.host if request.client else "?", request.headers.get("origin"), problem)
            raise HTTPException(403, problem)

    @property
    def section(self) -> dict:
        """A copy of this plugin's own config block (``config[<id>]``)."""
        return dict(self.config.get(self.id) or {})

    def core_url(self) -> str:
        """Core's own base URL from config (http://127.0.0.1:3850 by default)."""
        core = self.config.get("core") or {}
        return f"http://{core.get('host') or '127.0.0.1'}:{int(core.get('port') or 3850)}"

    async def reply(self, platform, text: str, to_user: str = "") -> None:
        """Say something as Core: posted into ``platform``'s real chat when Core is signed in there,
        else shown on the overlay (main.py ``_deliver_reply`` and the replies.<platform> setting)."""
        if self.bus is None or not text:
            return
        await self.bus.publish_reply(ChatReply(
            platform=platform, message=str(text), reply_to_user=to_user, target_platform=platform,
        ))

    def activity(self, text: str, kind: str = "game") -> None:
        """Add a line to the Live controls page's Stream events window, e.g.
        ``ctx.activity("Cash drop placed at the docks")``. ``kind`` is one of core/activity.py
        KINDS ("game" by default; "error" for a problem the streamer should see)."""
        if self.bus is not None and hasattr(self.bus, "note"):
            self.bus.note(kind, f"{self.id}: {text}")

    async def say(self, text: str, voice: str = "") -> bool:
        """Read ``text`` aloud through Core's text-to-speech (core/tts.py TtsEngine.say_plugin):
        only when the streamer has TTS on with the "Game plugins" trigger switched on, else it
        does nothing and returns False. ``voice`` "" = the voice picked for game plugins. The
        line goes through the same blocked-word filters as chat."""
        fn = getattr(self.bus, "say", None) if self.bus is not None else None
        if not callable(fn) or not text:
            return False
        try:
            return bool(await fn(self.id, str(text), voice))
        except Exception:
            log.exception("[%s] say failed", self.id)
            return False

    async def stage(self, action: str, value: Any = None) -> bool:
        """Send a stage command to Stream Rooms, e.g. ``await ctx.stage("curtain", "close")``
        (value open / close / reveal / toggle; the VTube Studio plugin closes the curtain while the
        streamer's face is lost). Same packet as the mods' !curtain (core/reactions.py send_stage).
        Only "curtain" is allowed here. False when Stream Rooms isn't connected."""
        fn = getattr(self.bus, "stage", None) if self.bus is not None else None
        if not callable(fn) or action != "curtain" or value not in ("open", "close", "reveal", "toggle"):
            return False
        try:
            return bool(await fn(action, value))
        except Exception:
            log.exception("[%s] stage failed", self.id)
            return False

    async def alert(self, payload: dict) -> None:
        """Show an alert on the alerts overlay; ``payload`` is a core.alerts.build_alert(...) dict."""
        if self.bus is not None:
            await self.bus.publish_alert(payload)


class BasePlugin(abc.ABC):
    """Contract every game plugin implements. ``config`` is Core's whole live config."""

    name: str = "base"

    def __init__(self, config: dict, ctx: Optional[PluginContext] = None):
        """``config`` is the config at load time; once ``ctx`` is set, ``self.config`` reads the live one."""
        self.ctx = ctx
        self.config = config
        self.enabled = True

    @property
    def config(self) -> dict:
        """Core's live config: dashboard saves replace it, and plugins see the new one at once."""
        ctx = getattr(self, "ctx", None)
        if ctx is not None:
            live = ctx.get_config()
            if live:
                return live
        return self._config

    @config.setter
    def config(self, value: dict) -> None:
        self._config = value

    @abc.abstractmethod
    async def start(self) -> None:
        """Connect to the game (called when Core starts with the plugin enabled). Must not block for long."""
        ...

    @abc.abstractmethod
    async def stop(self) -> None:
        """Disconnect and free resources (Core shutting down or the plugin switched off)."""
        ...

    @abc.abstractmethod
    async def execute(self, req: ExecuteRequest) -> dict:
        """
        Run an approved chat command of this plugin's group.
        Return e.g. {"success": True} or {"success": False, "error": "..."};
        a "reply" key is said back in chat.
        """
        ...

    async def on_metrics(self, snap: MetricsSnapshot) -> None:
        """Optional: live metrics every 2 s (viewers, CPM, power_level 0-15)."""
        pass

    async def health(self) -> bool:
        """True when the game link is up (shown on the dashboard's Status page)."""
        return True

    # ------------------------------------------------------------------
    # Optional hooks (Core checks with hasattr / getattr)
    # ------------------------------------------------------------------
    # overlay_catalog() -> list[{name, url, notes}]       Sources + Integrations lists
    # status() -> dict                                    extra Status-row fields (detail, error ...)
    # async state_fragment() -> dict                      merged into the overlay "update" payload
    # market_status() -> list[str]                        lines on the plugin's Gamer Stonks tab
    # service(name) -> Any                                what ctx.plugins.service(name) hands other
    #                                                     plugins, for each name in "provides"
    # apply_config(config) -> None                        after a dashboard save (hot settings)
    # attach_store(store)                                 older style; ctx.store also works
    #
    # Class-level (work while the game is off):
    # @classmethod routes(cls, router, get_running)       add FastAPI routes; get_running() -> instance | None
    # @staticmethod dividend_defaults(body, market_cfg)   {"symbol": ..., "rates": {...}}; Gamer Stonks asks
    #                                                     it for /api/market/dividend from a bridge that sends none


# Older name; outside code may still import it from games.base.
BaseGameIntegration = BasePlugin


class HttpPlugin(BasePlugin):
    """
    Manifest-only plugin: the game's bridge program speaks HTTP and Core relays to it.

    plugin.json:
      "kind": "http",
      "http": {
        "base_url_key": "bridge_url",              settings key holding the bridge address
        "health": "/stats",                        GET; 200 = healthy (and the body is kept as stats)
        "stats": "/stats",                         GET for fetch_stats (optional)
        "execute": "/command",                     POST {command, args, qty, user, platform} (optional)
        "metrics": "/api/metrics",                 POST {viewers, cpm, commands, powerLevel} (optional)
        "execute_error_hint": "..."                shown when the bridge can't be reached
      },
      "bridge_overlays": [{"name", "path", "notes"}]   pages the bridge serves itself
    """

    def __init__(self, config: dict, ctx: Optional[PluginContext] = None, manifest: Optional[dict] = None):
        """The bridge address is read here, from the plugin's settings key (``base_url_key``)."""
        super().__init__(config, ctx)
        self.manifest = manifest or {}
        self.name = str(self.manifest.get("id") or (ctx.id if ctx else "http"))
        self.http = dict(self.manifest.get("http") or {})
        section = (config or {}).get(self.name) or {}
        self.enabled = bool(section.get("enabled", False))
        key = str(self.http.get("base_url_key") or "bridge_url")
        default = str(((self.manifest.get("config_defaults") or {}).get(key)) or "http://127.0.0.1")
        self.bridge_url = str(section.get(key) or default).rstrip("/")
        self._client: Optional[httpx.AsyncClient] = None
        self.last_stats: dict = {}

    def _url(self, which: str) -> str:
        """Full bridge URL for one of the manifest's http paths, or "" when the manifest has none."""
        path = str(self.http.get(which) or "")
        return f"{self.bridge_url}/{path.lstrip('/')}" if path else ""

    def overlay_catalog(self) -> list[dict]:
        """The bridge's own overlay pages ("bridge_overlays" in plugin.json) as absolute URLs."""
        return [
            {"name": str(p.get("name") or p.get("path")), "url": urljoin(self.bridge_url + "/", str(p.get("path") or "")),
             "notes": str(p.get("notes") or "")}
            for p in self.manifest.get("bridge_overlays") or []
            if isinstance(p, dict)
        ]

    async def start(self) -> None:
        """Open the HTTP client (only when enabled); requests time out after 4 s."""
        if not self.enabled:
            return
        # X-Fridge-Core: Fridge bridges only accept writes that carry it
        self._client = httpx.AsyncClient(timeout=4.0, headers={"X-Fridge-Core": "1"})
        log.info("%s plugin ready (bridge=%s)", self.name, self.bridge_url)

    async def stop(self) -> None:
        """Close the HTTP client."""
        if self._client:
            await self._client.aclose()
            self._client = None

    async def execute(self, req: ExecuteRequest) -> dict:
        """POST the command to the bridge and return its JSON answer (or an error dict). Never raises."""
        if not self.enabled or not self._client:
            return {"success": False, "error": f"{self.name} plugin not running"}
        url = self._url("execute")
        if not url:
            return {"success": False, "error": f"{self.name} takes no chat commands", "command": req.command_name}
        payload = {
            "command": req.command_name,
            "args": list(req.args or []),
            "qty": int(req.qty or 1),
            "user": getattr(req.user, "username", "") if req.user is not None else "",
            "platform": req.platform.value if req.platform else "",
        }
        try:
            r = await self._client.post(url, json=payload)
        except Exception as exc:
            hint = str(self.http.get("execute_error_hint") or f"{self.name} bridge not reachable")
            return {"success": False, "error": f"{hint}: {exc}", "command": req.command_name}
        if r.status_code != 200:
            return {"success": False, "error": f"bridge HTTP {r.status_code}", "command": req.command_name}
        data = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        return data if isinstance(data, dict) else {"success": True, "raw": data}

    async def on_metrics(self, snap: MetricsSnapshot) -> None:
        """POST the metrics to the bridge; errors are ignored (it runs every 2 s)."""
        url = self._url("metrics")
        if not url or not self.enabled or not self._client:
            return
        try:
            await self._client.post(url, json={
                "viewers": snap.viewers,
                "cpm": snap.cpm,
                "commands": snap.command_rate,
                "powerLevel": snap.power_level,
            })
        except Exception:
            pass

    async def fetch_stats(self) -> dict:
        """GET the bridge's stats JSON (kept in ``last_stats``); {} when unreachable."""
        url = self._url("stats") or self._url("health")
        if not url or not self._client:
            return {}
        try:
            r = await self._client.get(url)
            if r.status_code == 200:
                data = r.json()
                if isinstance(data, dict):
                    self.last_stats = data
                    return data
        except Exception:
            pass
        return {}

    async def health(self) -> bool:
        """GET the health path: True on HTTP 200 (a JSON body is kept as ``last_stats``)."""
        url = self._url("health")
        if not self.enabled or not self._client or not url:
            return False
        try:
            r = await self._client.get(url)
        except Exception:
            return False
        if r.status_code != 200:
            return False
        if r.headers.get("content-type", "").startswith("application/json"):
            data = r.json()
            if isinstance(data, dict):
                self.last_stats = data
        return True
