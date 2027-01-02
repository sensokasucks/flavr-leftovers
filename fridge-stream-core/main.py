#!/usr/bin/env python3
"""
Fridge Stream Core – entry point.

Starts (all chat platforms and games are opt-in via config):
  - Platform adapters: Kick / Twitch / YouTube
  - Game plugins found in plugins/ (Minecraft, Factorio, Granvir, OpenTTD live in the flavr-game-plugins repo)
  - Command router + metrics aggregator
  - FastAPI HTTP/WS server on the configured port (default 3850)

How it fits together: adapters push ChatEvents onto the EventBus; StreamCore (below)
listens there and runs red flags, overlays (WebSocket broadcast), credits, the Paid list,
points, reactions, chat games and commands, then fans commands out to game plugins.
api/server.py serves overlays + WebSocket, api/admin_routes.py the dashboard API; both
read and call StreamCore through the shared CoreState (``self.state``).

Run by start.bat (or the workshop's "START Stream Core.bat"). Binds 127.0.0.1:3850 by
default (fixed by CLAUDE.md); STREAM_CORE_HOST / STREAM_CORE_PORT override it. The dashboard Restart button makes
_run() return True and main() then restarts the process (core/restart.py).
"""

from __future__ import annotations

import asyncio
import copy
import logging
import os
import signal
import sys
import time
from pathlib import Path

if sys.version_info < (3, 10):
    sys.stderr.write(
        "Fridge Stream Core needs Python 3.10 or newer.\n"
        f"This interpreter is {sys.version}\n"
    )
    raise SystemExit(1)

# Ensure project root is on path when run as script
ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    import uvicorn

    from core.config import (
        DEFAULTS,
        ConfigError,
        ensure_seed_files,
        load_config,
        resolve_commands_path,
        resolve_config_path,
    )
    from core.command_groups import resolve_active_groups
    from core.chat_pacer import ChatPacer
    from core.event_bus import EventBus
    from core.activity import ActivityLog, ActivityLogHandler
    from core.metrics import MetricsAggregator
    from core.permissions import PermissionManager
    from core.command_router import CommandRouter
    from core.models import ChatEvent, ChatReply, ChatUser, ExecuteRequest, Platform
    from core.alerts import ALERT_STYLE, build_alert
    from core.chat_style import CHAT_STYLE
    from core.store import Store
    from core.local_guard import is_placeholder_token, resolve_admin_token
    from core.credits import CreditsEngine
    from core.highlights import HighlightBoard
    from core.promos import PromoBoard
    from core.tts import TtsEngine
    from core.avatar_store import AvatarStore
    from core.media_library import default_library
    from core.widget_store import default_store as default_widgets
    from core.audience_looks import default_looks as default_audience_looks
    from core.red_flags import RedFlags, matching_recent
    from core.chat_flags import ChatFlags
    from core.paid import ALERT_KINDS as PAID_ALERT_KINDS, PaidLog, PRICED_ALERT_KINDS, split_amount_prefix
    from core.reactions import ReactionEngine
    from core.reaction_images import ReactionImages
    from core.chat_games import ChatGames
    from adapters.kick import KickAdapter
    from adapters.twitch import POWERUP_KINDS, TwitchAdapter
    from adapters.twitch_eventsub import bits_live as twitch_bits_live
    from adapters.youtube import YouTubeAdapter
    from core import plugin_manifest
    from core.plugins import PluginManager
    from api.server import create_app, CoreState
except ImportError as exc:
    sys.stderr.write(
        f"Missing a Python package: {exc}\n"
        "On Windows, double-click install.bat once.\n"
        "Or run:  python -m pip install -r requirements.txt\n"
    )
    raise SystemExit(1) from exc

log = logging.getLogger("main")

# chat_log.keep_days: how often Core trims old Chat history lines (seconds)
CHAT_TRIM_EVERY = 6 * 3600

# Game commands waiting for one game's bridge (StreamCore._on_execute -> _game_worker). A full line
# drops new commands for that game, with a Stream events note, instead of growing forever while a
# bridge is slow or down (each try can take the 4 s timeout of core/plugin_api.py HttpGamePlugin).
GAME_QUEUE_MAX = 200

# Chat platforms Core can start, stop and reconnect while running
# Where Core's replies go, per platform (config replies.kick / .twitch / .youtube); see
# CoreApp._reply_mode. Keep in step with the dashboard's "Where Core's replies go" selects
# (admin/index.html cfg-replies-*) and core/config.py DEFAULTS["replies"].
REPLY_MODES = ("auto", "chat", "overlay", "both")

PLATFORM_ADAPTERS = {
    "kick": KickAdapter,
    "twitch": TwitchAdapter,
    "youtube": YouTubeAdapter,
}


def default_player(config: dict) -> str:
    """{player} in command templates: core.player_name, else a game plugin's player_name."""
    name = str((config.get("core") or {}).get("player_name") or "").strip()
    if name:
        return name
    for pid in plugin_manifest.installed_ids():
        name = str((config.get(pid) or {}).get("player_name") or "").strip()
        if name:
            return name
    return "Player"


def _cmd_word(text: str) -> str:
    """A chatter's name as one safe command word (no spaces, no command prefix tricks)."""
    return "".join(ch for ch in str(text or "") if ch.isalnum() or ch in "_-.")[:40] or "someone"


class StreamCore:
    """Everything Core runs, wired together. One instance per process, built in _run().

    ``self.state`` (CoreState, api/server.py) is what the HTTP routes see: most parts are
    stored on it here, and admin saves replace ``state.config`` with a fresh dict, which
    ``_sync_live_config`` copies back into ``self.config``.
    """

    def __init__(self, config: dict):
        self.config = config
        self.bus = EventBus()
        # Stream events feed (core/activity.py): the Live page's window, GET /api/admin/activity.
        # Logged errors (and platform / plugin warnings) are copied in by ActivityLogHandler;
        # an older Core in this process (after a restart) has its handler swapped for this one.
        self.activity = ActivityLog()
        self.bus.activity = self.activity
        root_log = logging.getLogger()
        for h in list(root_log.handlers):
            if isinstance(h, ActivityLogHandler):
                root_log.removeHandler(h)
        root_log.addHandler(ActivityLogHandler(self.activity))
        # Chat smoothing (off unless chat_smoothing.<platform> is on); reads the live config
        self.bus.pacer = ChatPacer(
            self.bus.publish_chat,
            lambda: getattr(self, "state", None) and self.state.config or self.config,
        )
        self.metrics = MetricsAggregator(config)
        self.perms = PermissionManager(config, get_config=lambda: getattr(self, "state", None) and self.state.config or self.config)

        commands_path = ROOT / "config" / "commands.json"
        if not commands_path.exists():
            commands_path = ROOT / "config" / "commands.example.json"

        player = default_player(config)
        prefix = config.get("core", {}).get("command_prefix", "!")
        self.router = CommandRouter(
            commands_path=commands_path,
            permission_manager=self.perms,
            command_prefix=prefix,
            default_player=player,
            default_commands=plugin_manifest.default_commands,
        )

        self.adapters = {}
        # Platform config sections as last applied, so a save only reconnects what changed
        self._platform_applied: dict[str, dict] = {}
        self._platform_lock = asyncio.Lock()
        # Kick chatroom ids left over from a channel we switched away from
        self._kick_stale_rooms: set[str] = set()
        # Why a platform that is switched on isn't running (adapter gone, so keep its last word)
        self.platform_status: dict[str, dict] = {}
        self.games = {}
        self.state = CoreState()
        self.state.config = config
        # what Core started with: saves compare against it to say what needs a restart
        self.state.boot_config = copy.deepcopy(config)
        self.state.metrics = self.metrics
        self.state.router = self.router
        self.state.activity = self.activity
        self.state.adapters = self.adapters
        self.state.games = self.games

        # Chat log (opt-in) + unified points (SQLite under data/)
        db_path = ROOT / "data" / "stream_core.db"
        self.store = Store(db_path, config.get("points"), config.get("chat_log"))
        self.state.store = self.store
        self.credits = CreditsEngine(config, ROOT)
        self.state.credits = self.credits
        # Highlighted message (core/highlights.py): the chat line the streamer put on the
        # lower-third overlay, its queue, and the recent lines the chat windows pick from.
        # Each highlight that reaches the screen is also "Featured" in the end credits.
        self.highlights = HighlightBoard(config)
        self.highlights.on_change = self._send_highlight
        self.highlights.on_featured = self._credits_featured
        self.state.highlights = self.highlights
        # Merch & sponsors (core/promos.py): the streamer's merch and sponsors on the promo overlay
        # (by itself on a timer while live, or from the Live card), !merch / !sponsor, the end
        # credits' "Sponsored by" / "Merch" sections and the companion bot's /merch /sponsor.
        self.promos = PromoBoard(config)
        self.promos.on_change = self._send_promo
        self.promos.on_chat = self._promo_chat
        self.promos.on_note = lambda text: self.bus.note("command", text)
        self.promos.busy = self._promo_busy
        self.promos.picture_url = lambda name: default_library().url(name) or ""
        self.state.promos = self.promos
        # end of the alert on screen now (unix s; _on_alert sets it): promos wait for it
        self._alert_until = 0.0
        # Game plugins (plugins/<id>/): loaded now so their routes exist, started in start()
        self.plugins = PluginManager(
            get_config=lambda: self.state.config or self.config,
            games=self.games,
            store=self.store,
            bus=self.bus,
            broadcast=self._ws_broadcast,
            root=ROOT,
        )
        self.plugins.load_all()
        self.state.plugins = self.plugins
        # Chat reactions (emoji / commands → Stream Rooms or fallback overlay)
        self.reactions = ReactionEngine(
            get_config=lambda: self.state.config or self.config,
            store=self.store,
            perms=self.perms,
            data_dir=ROOT / "data",
            reply=self._reaction_reply,
            say=self._reaction_say,
            broadcast=self._ws_broadcast,
            groups_active=lambda: self.router.enabled_groups,
            command_prefix=lambda: self.router.prefix,
            images=ReactionImages(ROOT / "overlay" / "assets" / "reactions", ROOT / "data" / "reaction_images",
                                  library=default_library()),
        )
        self.state.reactions = self.reactions
        self.reactions.note = self.bus.note
        # Plugins hear every reaction (bus.on_reaction; the VTube Studio plugin plays them on the
        # model) and may close / open Stream Rooms' curtain (ctx.stage -> bus.stage).
        self.reactions.bus = self.bus
        self.bus.stage = self.reactions.send_stage
        # Chat games + crowd moments (combos, hype, polls, predictions, slots, heists ...)
        self.chat_games = ChatGames(
            get_config=lambda: self.state.config or self.config,
            store=self.store,
            perms=self.perms,
            reactions=self.reactions,
            data_dir=ROOT / "data",
            config_dir=ROOT / "config",
            reply=self._games_reply,
            broadcast=self._ws_broadcast,
            groups_active=lambda: self.router.enabled_groups,
            command_prefix=lambda: self.router.prefix,
        )
        self.state.chat_games = self.chat_games
        self.credits.extra = self._credits_extra
        # Stored files: one copy of each upload, used by alerts / chat / reactions / custom CSS.
        # Files dropped into overlay/assets/alerts|chat/ and older reaction uploads are copied in.
        self.state.media = default_library()
        # Chat widgets (StreamElements / Streamlabs code widgets) run by /overlay/widget.html
        self.state.widgets = default_widgets()
        # Stream Rooms' audience looks (bubbles and silhouettes), edited on the dashboard's Audience
        # looks page and sent to Stream Rooms over /ws after every save (core/audience_looks.py)
        self.state.audience_looks = default_audience_looks()
        self.state.audience_looks.on_change = self._send_audience_looks
        for style in (ALERT_STYLE, CHAT_STYLE, self.reactions.images):
            try:
                style.import_legacy()
            except Exception as e:  # never let a bad file stop Core from starting
                log.warning("Couldn't move %s files into the file library: %s", getattr(style, "name", "reaction"), e)

        # Chatter profile pictures saved by Core and served at /avatars/... (core/avatar_store.py)
        self.avatars = AvatarStore()
        self._avatars_cfg: dict = {}
        self.avatars.configure(config.get("avatars") or {})
        self._avatars_cfg = copy.deepcopy(config.get("avatars") or {})
        self.state.avatars = self.avatars
        self.state.apply_avatar_settings = self.apply_avatar_settings
        self.state.import_avatar_hide = self.import_avatar_hide
        # Red flags: phrases that put a chatter on a list kept off every overlay (core/red_flags.py)
        self.red_flags = RedFlags(self.store, config.get("red_flags"))
        self.state.red_flags = self.red_flags
        self.state.red_flag_hide = self.hide_flagged
        self.red_flags.staff = self._is_staff
        # Custom chat flags: the streamer's own flags with their own actions (core/chat_flags.py)
        self.chat_flags = ChatFlags(self.store, self.red_flags, (config.get("red_flags") or {}).get("custom"))
        self.state.chat_flags = self.chat_flags
        # Paid list: every paid message, tip and sub with a tick box (core/paid.py, Admin → Paid)
        self.paid = PaidLog(lambda: self.store)
        self.state.paid = self.paid
        # Text-to-speech (core/tts.py): lines go to the streamer's own TTS server and the audio is
        # played by the alerts overlay. Off until switched on (Setup → Read aloud (TTS)).
        self.tts = TtsEngine(
            get_config=lambda: self.state.config or self.config,
            data_dir=ROOT / "data",
            broadcast=self._ws_broadcast,
            note=self.bus.note,
            store=self.store,
            is_admin=lambda user: self.perms.has_permission(user, "admin"),
            prefix=lambda: self.router.prefix,
            red_flag_phrases=lambda: list(self.red_flags.phrases),
        )
        self.state.tts = self.tts
        # a game plugin's ctx.say(...) (core/plugin_api.py PluginContext.say) lands here
        self.bus.say = self.tts.say_plugin
        # a highlight reaching the screen is read aloud when that trigger is on
        self.highlights.on_shown = self.tts.on_highlight

        # Video requests + the Discord bot that takes them (core/video_requests.py, core/discord_bot.py;
        # Setup → Discord & video requests, Live card "Video requests"). Both off until switched on.
        from core.discord_bot import DiscordBot
        from core.video_requests import VideoRequestQueue
        self.video_requests = VideoRequestQueue(
            get_config=lambda: self.state.config or self.config,
            data_dir=ROOT / "data",
            send_stage=self.reactions.send_stage,
            rooms_state=lambda: self.reactions.rooms_state,
            note=lambda text, kind: self.bus.note(kind, text),
        )
        self.state.video_requests = self.video_requests
        self.discord = DiscordBot(
            get_config=lambda: self.state.config or self.config,
            queue=self.video_requests,
            note=lambda text, kind: self.bus.note(kind, text),
        )
        self.state.discord = self.discord

        # Stream start / end (core/stream_state.py): the adapters say when each platform goes live or
        # offline (bus.report_live); one stream spans every platform and short drops. A start can begin
        # a new credits session (credits.auto_session, Credits page) and goes to the companion bot.
        from core.stream_state import StreamState
        from core.companion_link import CompanionLink
        self.stream = StreamState(get_config=lambda: self.state.config or self.config, data_dir=ROOT / "data")
        self.bus.stream = self.stream
        self.state.stream = self.stream
        self.stream.add_listener(self._stream_changed)
        # Companion bot link (core/companion_link.py): Core sends heartbeats, stream changes, alerts and a
        # points / queue copy to an always-on bot on another home PC. Off until set up (Setup → Discord &
        # video requests → Companion bot); Core only sends, it opens no port. With companion.send_chat it
        # also sends saved chat (store.chat_after) for the bot's /said search, and clears follow
        # (store.on_chat_cleared).
        self.companion = CompanionLink(
            get_config=lambda: self.state.config or self.config,
            heartbeat=self._companion_heartbeat,
            snapshot=self._companion_snapshot,
            chat_after=self.store.chat_after,
            # Merch & sponsors for the companion's /merch and /sponsor (core/promos.py)
            promos=lambda: self.promos.companion_list(),
        )
        self.store.on_chat_cleared = self.companion.chat_cleared
        self.state.companion = self.companion
        # promos: "is the streamer live, and for how long" (seconds) for the rotation's timer
        self.promos.live_for = self._promo_live_for
        # Chat moments (core/chat_moments.py): a sudden burst of chat during a stream goes to the companion
        # bot for its after-stream recap; with moments.twitch_clips on, Twitch makes a clip of it too
        from core.chat_moments import ChatMoments
        self.moments = ChatMoments(
            get_config=lambda: self.state.config or self.config,
            get_cpm=lambda: self.metrics.cpm,
            is_live=lambda: bool(self.stream.live),
            send=lambda m: self.companion.send("moment", m),
            make_clip=self._twitch_clip,
            twitch_live=lambda: "twitch" in self.stream.live_platforms(),
            link_on=lambda: not self.companion.why_not(),
        )
        self.stream.add_listener(self.companion.stream_changed)

        self._metrics_task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        # Recent chat for overlays that connect mid-stream (newest last)
        self.recent_chat: list[dict] = []
        self.recent_chat_max = 40
        self.recent_alerts: list[dict] = []
        self.recent_alerts_max = 8
        # Recent command replies (the reply screen / replies overlay catch up on connect)
        self.recent_replies: list[dict] = []
        self.recent_replies_max = 20
        # Replies being posted into chat (_on_reply runs each in a task); the lock keeps their order
        self._reply_tasks: set[asyncio.Task] = set()
        self._reply_lock = asyncio.Lock()

    async def start(self) -> None:
        """Subscribe the handlers to the bus and start plugins, chat platforms and background loops."""
        # Chat lines are written to the database in batches by one task
        self.store.start_writer()
        # Wire chat → command router + overlay broadcast
        self.bus.on_chat(self._on_chat)
        self.state.recent_chat = self.recent_chat
        self.state.recent_replies = self.recent_replies

        # Wire successful executes → metrics
        self.bus.on_execute(self._on_execute)

        # Wire metrics → game integrations + WS broadcast
        self.bus.on_metrics(self._on_metrics)

        # Start the enabled game plugins (all opt-in; a broken one is logged and skipped)
        await self.plugins.start_enabled()

        # Start chat adapters (all opt-in — default enabled=false)
        await self._start_all_platforms()

        self.refresh_command_groups()
        self.state.reload_commands = self.reload_commands_live
        self.state.refresh_command_groups = self.refresh_command_groups

        # Outbound chat replies: posted into the platform's chat and/or shown on the overlay
        # (replies.<platform> mode, see _reply_mode)
        self.bus.on_reply(self._on_reply)

        # Stream alerts (admin test tab + paid chat)
        self.bus.on_alert(self._on_alert)

        # Late user info (Kick profile pictures) → overlays + recent chat history
        self.bus.on_user_update(self._on_user_update)

        # Mod deletes / timeouts / bans / clears → overlays mark the lines .deleted and drop them
        self.bus.on_chat_removed(self._on_chat_removed)
        self.state.fire_alert = self.fire_alert
        self.state.recent_alerts = self.recent_alerts

        # Admin integrations test bench
        self.state.test_command = self.test_command
        self.state.test_metrics = self.test_metrics
        self.state.core = self
        self.state.apply_credits = self.apply_credits_config
        self.state.apply_platforms = self.apply_platforms

        # Periodic metrics publish
        self._metrics_task = asyncio.create_task(self._metrics_loop(), name="metrics-loop")
        self._credits_task = asyncio.create_task(self._credits_persist_loop(), name="credits-persist")
        self._chat_trim_task = asyncio.create_task(self._chat_trim_loop(), name="chat-trim")
        self._games_task = asyncio.create_task(self._games_loop(), name="chat-games")
        # Highlighted message auto-hide (highlight.hold_sec)
        self._highlight_task = asyncio.create_task(self.highlights.run(self._stop), name="highlight-timer")
        # Merch & sponsors timer: hides a promo after show_sec, runs the rotation (promos.rotation)
        self._promo_task = asyncio.create_task(self.promos.run(self._stop), name="promo-timer")
        # Text-to-speech worker: one line at a time; re-checks a "down" server every 30 s
        self._tts_task = asyncio.create_task(self.tts.run(self._stop), name="tts-worker")
        # Video requests: watch Stream Rooms' "video ended" count (play_on: rooms); Discord bot login
        self._vr_task = asyncio.create_task(self.video_requests.watch_rooms(self._stop), name="video-requests")
        self.discord.start()
        # a stream saved as live before a restart gets stream.restart_grace_min to come back
        self.stream.resume_timer()
        self.companion.start()
        if (self.config.get("core") or {}).get("watch_config", True):
            self._config_watch_task = asyncio.create_task(
                self._config_watch_loop(), name="config-watch"
            )

        loose = self.perms.ambiguous_entries()
        if loose:
            log.warning(
                "Kick and Twitch are both on, so plain names in permissions only count for your own "
                "channel. Write these as kick:name or twitch:name to keep them admin/mod: %s",
                ", ".join(loose),
            )
        log.info("Stream Core started")

    # ------------------------------------------------------------------
    # Chat platforms (hot-applied, no restart)
    # ------------------------------------------------------------------

    async def _start_all_platforms(self) -> None:
        """One bad platform setting is logged and shown on Status; it never stops Core starting."""
        for name in PLATFORM_ADAPTERS:
            try:
                await self._start_platform(name)
            except Exception as exc:
                log.exception("%s adapter failed to start", name)
                self.platform_status[name] = {
                    "state": "stopped", "connected": False, "last_message_at": None,
                    "last_error": f"{name.title()} could not start: {exc}",
                }

    async def _start_platform(self, name: str) -> None:
        """Start one adapter if ``<name>.enabled``; an adapter that won't run keeps its reason in platform_status."""
        section = self.config.get(name) or {}
        self.platform_status.pop(name, None)
        if not section.get("enabled", False):
            log.info("%s adapter disabled (%s.enabled=false)", name.title(), name)
            self._platform_applied[name] = copy.deepcopy(section)
            return
        try:
            adapter = PLATFORM_ADAPTERS[name](self.config, self.bus, self.metrics)
            await adapter.start()
        finally:
            # Kick may write a resolved chatroom_id back into config while starting
            self._platform_applied[name] = copy.deepcopy(self.config.get(name) or {})
        if getattr(adapter, "_running", False):
            self.adapters[name] = adapter
        else:
            # start() already logged why (channel not set, ...); keep it for the dashboard
            info = adapter.status_info() if hasattr(adapter, "status_info") else {}
            await adapter.stop()
            self.platform_status[name] = {**info, "state": "stopped", "connected": False}

    def platform_info(self, name: str) -> dict:
        """state / connected / last_error / last_message_at for one platform (Status page)."""
        adapter = self.adapters.get(name)
        if adapter is not None and hasattr(adapter, "status_info"):
            return adapter.status_info()
        return dict(self.platform_status.get(name) or {})

    async def _stop_platform(self, name: str) -> None:
        """Stop one adapter (errors only logged) and drop its viewer count."""
        adapter = self.adapters.pop(name, None)
        if adapter:
            try:
                await adapter.stop()
            except Exception:
                log.exception("%s adapter stop failed", name)
        self.metrics.clear_viewers(name)

    @staticmethod
    def _platform_changed(new: dict, old: dict | None) -> bool:
        """Does this platform's config section differ enough from the applied one to reconnect?"""
        if old is None:
            return True
        # chatroom_id is a cached lookup: gaining one is a change, losing one is not
        strip = lambda d: {k: v for k, v in d.items() if k != "chatroom_id"}
        if strip(new) != strip(old):
            return True
        return new.get("chatroom_id") not in (None, "", old.get("chatroom_id"))

    def _kick_room_found_live(self, name: str, section: dict, old: dict | None) -> bool:
        """True when the only change is a chatroom_id the running Kick adapter saved itself."""
        if name != "kick" or old is None:
            return False
        strip = lambda d: {k: v for k, v in d.items() if k != "chatroom_id"}
        if strip(section) != strip(old):
            return False
        adapter = self.adapters.get("kick")
        room = getattr(adapter, "chatroom_id", None)
        return bool(room) and str(room) == str(section.get("chatroom_id"))

    def _forget_kick_room(self, section: dict, old: dict | None) -> dict:
        """Drop a chatroom_id that belongs to the previous Kick channel."""
        room = section.get("chatroom_id")
        if old is not None and section.get("channel_slug") != old.get("channel_slug"):
            if room not in (None, "") and room == old.get("chatroom_id"):
                self._kick_stale_rooms.add(str(room))
        if room in (None, "") or str(room) not in self._kick_stale_rooms:
            return section
        section = {k: v for k, v in section.items() if k != "chatroom_id"}
        self.config["kick"] = section
        try:
            from core.config import save_config

            disk = load_config()
            kick = dict(disk.get("kick") or {})
            if str(kick.get("chatroom_id")) == str(room):
                kick.pop("chatroom_id", None)
                disk["kick"] = kick
                save_config(disk)
        except Exception:
            log.exception("Could not clear old kick.chatroom_id from config.yaml")
        return section

    async def apply_platforms(self, force: tuple | list = ()) -> dict:
        """Reconnect only the chat platforms whose config changed (or in ``force``)."""
        async with self._platform_lock:
            self._sync_live_config()
            changed = []
            for name in PLATFORM_ADAPTERS:
                section = self.config.get(name) or {}
                old = self._platform_applied.get(name)
                if name == "kick":
                    section = self._forget_kick_room(section, old)
                if name not in force and not self._platform_changed(section, old):
                    continue
                if name not in force and self._kick_room_found_live(name, section, old):
                    # the running adapter found (and saved) this chatroom id itself: no reconnect
                    self._platform_applied[name] = copy.deepcopy(section)
                    continue
                log.info("Applying %s settings (reconnecting)", name)
                await self._stop_platform(name)
                try:
                    await self._start_platform(name)
                except Exception as exc:
                    log.exception("%s adapter failed to start", name)
                    self.platform_status[name] = {
                        "state": "stopped", "connected": False, "last_message_at": None,
                        "last_error": f"{name.title()} could not start: {exc}",
                    }
                changed.append(name)
            return {"changed": changed, "running": sorted(self.adapters)}

    def apply_live_config(self) -> None:
        """Hot-apply the parts of config that do not need a restart."""
        self.refresh_command_groups()
        self.apply_credits_config()
        self.plugins.apply_config(self.config)
        # Merch & sponsors (a hand edit of the promos: block in config.yaml)
        self.promos.configure(self.config)

    async def _config_watch_loop(self) -> None:
        """Pick up hand edits to config.yaml (Notepad, wizard.py) without a restart."""
        path = resolve_config_path()
        last = path.stat().st_mtime if path and path.exists() else None
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=2.0)
                break
            except asyncio.TimeoutError:
                pass
            try:
                path = resolve_config_path()
                mtime = path.stat().st_mtime if path and path.exists() else None
                if mtime is None or mtime == last:
                    continue
                last = mtime
                try:
                    fresh = load_config()
                except ConfigError as exc:
                    log.warning("config.yaml changed but could not be read; keeping current settings. %s", exc)
                    continue
                self.state.config = fresh
                self.apply_live_config()
                info = await self.apply_platforms()
                if info["changed"]:
                    log.info("config.yaml changed: reconnected %s", ", ".join(info["changed"]))
            except Exception:
                log.exception("config watch failed")

    def _sync_live_config(self) -> None:
        """Admin saves replace state.config with a fresh dict; follow it."""
        live = getattr(self.state, "config", None)
        if isinstance(live, dict) and live is not self.config:
            self.config = live

    def refresh_command_groups(self) -> list:
        """Recompute active groups from config + running games (no restart)."""
        self._sync_live_config()
        extra = self.router.known_groups() if self.router else set()
        groups = resolve_active_groups(self.config, self.games.keys(), extra)
        self.router.set_enabled_groups(groups)
        return sorted(self.router.enabled_groups)

    def reload_commands_live(self) -> dict:
        """Hot-reload commands.json + prefix/player + group enablement."""
        path = resolve_commands_path()
        prefix = (self.config.get("core") or {}).get("command_prefix", "!")
        player = default_player(self.config)
        info = self.router.reload(path, command_prefix=prefix, default_player=player)
        groups = self.refresh_command_groups()
        info["groups_active"] = groups
        log.info(
            "Hot-reloaded commands: %s defs, %s conflicts, groups=%s",
            info.get("loaded"),
            len(info.get("conflicts") or []),
            groups,
        )
        return info

    def apply_credits_config(self) -> dict:
        """Hot-apply credits.enabled / look from in-memory config (no restart)."""
        self._sync_live_config()
        self.credits.configure(self.config)
        return {
            "enabled": self.credits.enabled,
            "count": len(self.credits.chatters),
        }

    async def _games_loop(self) -> None:
        """Timers for chat games (poll / prediction / heist ends, hype meter, countdowns)."""
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=0.5)
                break
            except asyncio.TimeoutError:
                try:
                    await self.chat_games.tick()
                    # a new rating (or title) changes the end credits: resend the roster
                    line = self._credits_extra().get("rating_line", "") if self.credits.enabled else ""
                    if line != getattr(self, "_last_rating_line", "") and self.state.ws_manager:
                        self._last_rating_line = line
                        self.state.ws_manager.push_roster(self.credits.snapshot)
                except Exception:
                    log.exception("chat games tick failed")

    def _credits_extra(self) -> dict:
        """Chat games bits for the end credits: regulars' titles and tonight's rating."""
        games = self.chat_games
        out = {"titles": {}, "rating_line": "", "promos": []}
        try:
            # Merch & sponsors: "Sponsored by" / "Merch" near the end of the roll (core/promos.py)
            out["promos"] = self.promos.credits_list()
        except Exception:
            log.exception("credits promos failed")
        try:
            for c in self.credits.chatters.values():
                t = games.title_by_name(c.platform, c.username)
                if t:
                    out["titles"][c.key] = t
            s = games._stream
            if s and games.on("rate"):
                out["rating_line"] = games.rate.credits_line(s.get("id"))
        except Exception:
            log.exception("credits extras failed")
        return out

    async def _credits_persist_loop(self) -> None:
        """Save the credits roster every 10 s when it changed."""
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=10)
                break
            except asyncio.TimeoutError:
                try:
                    await self.credits.save_if_dirty_async()
                except Exception:
                    log.exception("credits persist failed")

    async def _chat_trim_loop(self) -> None:
        """``chat_log.keep_days``: trim old Chat history lines a minute after start, then every 6 hours."""
        wait = 60.0
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=wait)
                break
            except asyncio.TimeoutError:
                pass
            wait = CHAT_TRIM_EVERY
            try:
                live = getattr(self.state, "config", None) or self.config
                self.store.configure_chat_log(live.get("chat_log"))
                await self.store.trim_chat_log()
            except Exception:
                log.exception("chat history trim failed")

    @staticmethod
    async def _end_task(task: "asyncio.Task | None", label: str) -> None:
        """Cancel one background loop and wait for it (``stop``). A loop that had already died with an error
        re-raises that error here: it is logged and the shutdown goes on (helper scan 2026-12-17, "stop aborts on
        the first error")."""
        if task is None:
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception:
            log.exception("%s loop had failed before stop", label)

    @staticmethod
    async def _stop_step(label: str, fn, *args) -> None:
        """Run one shutdown step (a plain function or a coroutine function); an error is logged and the next
        step still runs (``stop``)."""
        try:
            out = fn(*args)
            if asyncio.iscoroutine(out):
                await out
        except Exception:
            log.exception("%s failed on stop", label)

    async def stop(self) -> None:
        """Stop loops, refund points held in open games and paid !tts lines, save what is pending
        (chat games, credits, chat log), then adapters and games. Called once by _run's finally.
        Every step is guarded (``_end_task`` / ``_stop_step``, helper scan 2026-12-17): before, the first error
        (a loop that had died, one adapter's stop) skipped the rest, so the chat writer, the game plugins and
        their own databases (PluginManager.stop_all, which was never called) could be left open."""
        self._stop.set()
        await self._end_task(getattr(self, "_chat_trim_task", None), "chat trim")
        await self._end_task(self._metrics_task, "metrics")
        if getattr(self, "_games_task", None):
            await self._end_task(self._games_task, "chat games")
            await self._stop_step("chat games save", self.chat_games.tick_save)
        # Points held by things that live only in memory go back BEFORE the chat platforms and the
        # points writer stop (helper scan 2026-12-17): open prediction bets, waiting duels, a heist
        # crew still forming (core/chat_games ChatGames.close_for_stop) and paid !tts lines still
        # waiting to be read (core/tts.py refund_waiting).
        await self._stop_step("chat games refund", self.chat_games.close_for_stop)
        await self._stop_step("chat games save", self.chat_games.tick_save)
        await self._stop_step("tts refund", self.tts.refund_waiting)
        await self._stop_step("Discord bot", self.discord.stop)
        await self._stop_step("companion link", self.companion.stop)
        await self._end_task(getattr(self, "_highlight_task", None), "highlight")
        await self._end_task(getattr(self, "_promo_task", None), "promos")
        await self._end_task(getattr(self, "_config_watch_task", None), "config watch")
        if getattr(self, "_credits_task", None):
            await self._end_task(self._credits_task, "credits")
            await self._stop_step("credits save", self.credits.save_if_dirty)

        for name in list(self.adapters):
            await self._stop_step(f"{name} adapter", self._stop_platform, name)
        await self._stop_step("chat writer", self.store.stop_writer)   # writes what is still queued
        await self._stop_step("chatter pictures", self.avatars.stop)
        # game command workers (_game_queue) first: commands still waiting for a bridge are dropped
        for gname, task in list(getattr(self, "_game_workers", {}).items()):
            await self._end_task(task, f"{gname} command queue")
        # the game plugins, dependents first, and their own databases (ctx.db); self.games is the same dict
        await self._stop_step("game plugins", self.plugins.stop_all)
        for gname, game in list(self.games.items()):          # anything stop_all didn't know (none today)
            await self._stop_step(f"game {gname}", game.stop)
        log.info("Stream Core stopped")

    # ------------------------------------------------------------------
    # Event handlers
    # ------------------------------------------------------------------

    async def _on_chat(self, event: ChatEvent) -> None:
        """Every chat line from every platform (EventBus ``on_chat``). Order matters:

        flags / red flags (may hide the line) -> overlay broadcast + catch-up history ->
        credits -> Paid list / paid alert -> chat log + points -> !tts / chat read aloud (core/tts.py)
        -> reactions -> chat games -> command router (Core command, or ``publish_execute`` to the game plugins).
        """
        # Red-flagged chatters (or the line that flags them) never reach an overlay or Stream Rooms
        live = getattr(self.state, "config", None) or self.config
        self.red_flags.configure(live.get("red_flags"))
        self.chat_flags.configure((live.get("red_flags") or {}).get("custom"))
        self.store.configure_chat_log(live.get("chat_log"))
        u = event.user
        plat = event.platform.value
        # custom flags first: one set to "red-flag them too" decides whether this line shows
        try:
            # Core's own echoed reply (event.from_core) is never checked: a flag answering it
            # would make Core talk to itself
            hits = [] if event.from_core else await self.chat_flags.check(event)
        except Exception:
            log.exception("chat flag check failed")
            hits = []
        newly_red = False
        for hit in hits:
            if hit["flag"].hide and not self.red_flags.is_flagged(plat, str(u.id or ""), u.username, u.display_name):
                try:
                    await self.red_flags.flag(plat, str(u.id or ""), u.username, u.display_name,
                                              phrase=hit["phrase"], message=event.message or "",
                                              source="flag:" + hit["flag"].id)
                    newly_red = True
                except Exception:
                    log.exception("red flag from a custom flag failed")
        try:
            flagged = None if event.from_core else await self.red_flags.check(event)
        except Exception:
            log.exception("red flag check failed")
            flagged = None
        if flagged is not None and newly_red:
            flagged["new"] = True
        keep = self.chat_flags.keeps_log(plat, str(u.id or ""), u.username, u.display_name)
        if hits:
            await self._flag_actions(event, hits, hidden=flagged is not None)
        if flagged is not None:
            await self._on_flagged_chat(event, flagged, keep=keep)
            return
        # Regulars' titles ride along on the chat packet (name tags in Stream Rooms)
        try:
            await self.chat_games.observe_user(event)
        except Exception:
            log.exception("chat games attendance failed")
        title = self.chat_games.title_for(event.user)
        await self.apply_avatar_settings()
        hidden = self.avatars.is_hidden(plat, event.user.username, event.user.display_name)
        picture = None if hidden else event.user.profile_image_url
        local = "" if hidden else self.avatars.local_url(plat, str(event.user.id))
        # Always push to chat overlay clients (emotes live in the raw message text)
        payload = {
            "type": "chat",
            "data": {
                "platform": event.platform.value,
                "message_id": event.message_id,
                "message": event.message,
                "timestamp": event.timestamp,
                # emote ranges (Twitch native + BTTV/FFZ/7TV); Kick uses inline tokens
                "emotes": list(event.emotes or []),
                "user": {
                    "id": event.user.id,
                    "username": event.user.username,
                    "display_name": event.user.display_name,
                    "color": event.user.color,
                    "profile_image_url": picture,
                    # Core's own copy (/avatars/...), "" until it's downloaded
                    "avatar_local": local,
                    "is_mod": event.user.is_mod,
                    "is_vip": event.user.is_vip,
                    "is_subscriber": event.user.is_subscriber,
                    "badges": event.user.badges,
                    "title": title,
                },
                # a reply made with the platform's reply button: who it answers and a short quote
                "reply_to": event.reply_to,
                # Super Chat / Kicks / Bits: the overlay and Stream Rooms mark these
                "is_paid": event.is_paid,
                "paid_amount": event.paid_amount,
                "paid_currency": event.paid_currency,
                # Twitch channel-point styles: "highlighted" / "gigantified" / "animated" / None
                "highlight": event.highlight,
                # Core's own reply posted into the platform's chat and echoed back: drawn as a
                # Stream Core line (chat.js "system" style)
                "is_system": bool(event.from_core),
                "from_core": bool(event.from_core),
            },
        }
        self.recent_chat.append(payload["data"])
        # the dashboard / phone chat windows pick highlights from this list
        self.highlights.note_chat(payload["data"])
        if not hidden:
            self.avatars.note(plat, str(event.user.id), event.user.profile_image_url or "",
                              event.user.username, event.user.display_name, on_ready=self._avatar_ready)
        if len(self.recent_chat) > self.recent_chat_max:
            del self.recent_chat[:-self.recent_chat_max]

        if self.state.ws_manager:
            try:
                await self.state.ws_manager.broadcast(payload)
            except Exception:
                log.exception("chat WS broadcast failed")

        if event.from_core:
            # Core's own reply echoed back by the platform: logged, but no points, credits,
            # reactions or commands (a reply starting with "!" must not run as the streamer)
            try:
                self.store.submit_chat(event, award=False, keep=keep)
            except Exception:
                log.exception("store.submit_chat failed")
            return

        try:
            added = self.credits.ingest(event)
            if added and self.state.ws_manager:
                # throttled, and only to the credits overlay / Credits tab (api/server.py)
                self.state.ws_manager.push_roster(self.credits.snapshot)
        except Exception:
            log.exception("credits ingest failed")

        # Paid Super Chat / bits / donations → alert overlay, and the Paid list
        await self._note_paid_chat(event, local or picture or "")
        if event.is_paid:
            await self._alert_from_paid_chat(event)

        # Mark command flag before logging so history knows
        is_cmd = self.router.parse_message(event)

        # Persist chat + award in-house points: queued for the batched database writer, so the
        # platform's read loop never waits for the disk (core/store.py start_writer)
        try:
            self.store.submit_chat(event, keep=keep)
        except Exception:
            log.exception("store.submit_chat failed")

        # Chat reactions (emoji anywhere; !commands the router doesn't own), then chat games
        # (they watch every message for combos / hype; commands nobody else took)
        name = (event.command_name or "").lower() if is_cmd else ""
        router_owns = bool(is_cmd and (name == "permit" or self.router.find(name)))
        taken = False
        if not is_cmd:
            # Merch & sponsors: a timed chat post waits for promos.limits.chat_min_lines new lines
            self.promos.note_chat()
        elif not router_owns:
            # !merch / !sponsor (core/promos.py; the words are settings on the Merch & sponsors page)
            taken, answer = self.promos.handle_command(name)
            if answer:
                await self.bus.publish_reply(ChatReply(
                    platform=event.platform, message=answer,
                    reply_to_user=event.user.display_name or event.user.username,
                    reply_to_message_id=event.message_id, target_platform=event.platform,
                    source="promo"))
        # !tts (core/tts.py handle_command): read the chatter's message aloud, for points
        if is_cmd and not router_owns and not taken:
            try:
                taken, answer = await self.tts.handle_command(event)
                if answer:
                    await self._reaction_reply(event, answer)
            except Exception:
                log.exception("!tts failed")
        if taken:
            self.metrics.record_command()
            return
        if not is_cmd:
            # chosen chat lines read aloud (tts.triggers.chat: who, 1 in N, gap), before reactions
            # and chat games so a line with a reaction emoji is still read
            try:
                self.tts.on_chat(event)
            except Exception:
                log.exception("tts chat line failed")
        try:
            taken = await self.reactions.handle_chat(event, router_owns_command=router_owns)
        except Exception:
            log.exception("reactions failed")
        try:
            if await self.chat_games.handle_chat(event, command_taken=taken or router_owns):
                taken = True
        except Exception:
            log.exception("chat games failed")
        if taken:
            self.metrics.record_command()
            return

        if not is_cmd:
            return

        req, reason = self.router.try_execute(event)
        if req is None:
            if reason and reason not in ("not a command", "permit handled"):
                log.info("Command rejected (%s): %s", reason, event.message)
            return

        cmd_def = self.router.find(req.command_name)
        # Stream events window: every command that passed the router (core and game ones)
        self.bus.note("command", f"{self.router.prefix}{req.command_name} by "
                      f"{event.user.display_name or event.user.username}"
                      + (f" ({cmd_def.group})" if cmd_def and cmd_def.group and cmd_def.group != "core" else ""),
                      event.platform.value)
        # Core-handled commands (points, help, future polls) — no game fan-out
        if cmd_def and (cmd_def.handler or "game") == "core":
            await self._handle_core_command(event, req, cmd_def)
            return

        log.info(
            "Command OK: %s → %s (by %s)",
            req.command_name, req.template, event.user.username,
        )
        await self.bus.publish_execute(req)

    async def _handle_core_command(self, event: ChatEvent, req: ExecuteRequest, cmd_def) -> None:
        """Commands with ``handler: core`` in commands.json, picked by their ``special``; the answer is a reply."""
        special = (cmd_def.special or req.special or "").lower()
        text = None
        if special == "points_balance":
            try:
                bal = await self.store.get_balance_for_platform(
                    event.platform.value, event.user.id, event.user.username
                )
            except AttributeError:
                # Fallback if store helper not present yet
                bal = None
                try:
                    user = await self.store.find_user_by_identity(
                        event.platform.value, event.user.id
                    )
                    if user:
                        bal = user.get("points")
                except Exception:
                    log.exception("points lookup failed")
            if bal is None:
                text = f"@{event.user.display_name or event.user.username}: no points account yet — chat a bit first!"
            else:
                text = f"@{event.user.display_name or event.user.username}: you have {bal} points"
        elif special == "credit_set":
            if not self.credits.enabled:
                text = "Credits are off."
            else:
                from core.models import PermissionLevel
                need = (self.credits.command_permission or "mod").lower()
                if need == "public":
                    ok = True
                elif need == "mod":
                    ok = self.perms.has_permission(event.user, PermissionLevel.MOD) or event.user.is_mod
                else:
                    ok = self.perms.has_permission(event.user, PermissionLevel.ADMIN)
                if not ok:
                    text = "Only mods / admins can set credits."
                else:
                    text = self.credits.apply_credit_command(
                        event.message,
                        event.platform.value,
                        event.user.username,
                    )
                    if self.state.ws_manager:
                        await self.state.ws_manager.broadcast(
                            {"type": "credits_roster", "data": self.credits.snapshot()}
                        )
        elif special == "credits_count":
            text = f"Credits roster: {len(self.credits.chatters)} unique chatters"
        elif self.plugins.special_owner(special) is not None:
            # A plugin answers this one (plugin.json "specials", e.g. Gamer Stonks' market_buy)
            text = await self._plugin_special(special, req)
            if text is None:
                return
        elif special == "help":
            names = sorted({
                c.name for c in self.router.commands.values()
                if c.enabled and (c.group or "core") in self.router.enabled_groups
            } | set(self._extra_command_names()))
            prefix = self.router.prefix
            listing = ", ".join(f"{prefix}{n}" for n in names[:45])
            text = f"Commands: {listing}" if listing else "No commands active right now."
        else:
            log.info("Unhandled core special=%s cmd=%s", special, req.command_name)
            return

        self.metrics.record_command()
        reply = ChatReply(
            platform=event.platform,
            message=text,
            reply_to_user=event.user.display_name or event.user.username,
            reply_to_message_id=event.message_id,
            target_platform=event.platform,
        )
        await self.bus.publish_reply(reply)

    async def _plugin_special(self, special: str, req: ExecuteRequest) -> str | None:
        """Hand a core command's special to the running plugin that lists it; its "reply" is said."""
        pid = self.plugins.special_owner(special)
        inst = self.games.get(pid) if pid else None
        if inst is None:
            log.info("Command %s needs the %s plugin, which isn't running", req.command_name, pid)
            return None
        req.special = special
        try:
            result = await inst.execute(req)
        except Exception:
            log.exception("[%s] special %s failed", pid, special)
            return None
        reply = result.get("reply") if isinstance(result, dict) else None
        return str(reply) if reply else None

    def _extra_command_names(self) -> list:
        """Reaction + chat game commands that are on (for !help)."""
        out = []
        try:
            if self.reactions.active():
                for e in self.reactions.cfg["entries"]:
                    if self.reactions.entry_usable(e)[0]:
                        out.extend(e["commands"][:1])
            games = self.chat_games.command_names()
            out.extend(n for n in games if not n.isdigit())
        except Exception:
            log.exception("help listing failed")
        return out

    async def _games_reply(self, event, text: str) -> None:
        """Chat games answer through the same reply path as commands (real chat or overlay, ``_deliver_reply``)."""
        from core.models import Platform
        if event is None:
            try:
                plat = Platform(next(iter(self.adapters)))
            except (StopIteration, ValueError):
                plat = Platform.KICK
            await self.bus.publish_reply(ChatReply(platform=plat, message=text, source="chat_game"))
            return
        await self.bus.publish_reply(ChatReply(
            platform=event.platform,
            message=text,
            reply_to_user=event.user.display_name or event.user.username,
            reply_to_message_id=event.message_id,
            target_platform=event.platform,
            source="chat_game",
        ))

    def _credits_featured(self, platform: str, username: str, display_name: str, quote: str) -> None:
        """HighlightBoard.on_featured: a highlight reached the screen. That chatter goes in the end
        credits' "Featured" section (core/credits.py CreditsEngine.feature) and the credits overlay
        gets the new roster."""
        if self.credits.feature(platform, username, display_name, quote) and self.state.ws_manager:
            self.state.ws_manager.push_roster(self.credits.snapshot)

    async def _send_promo(self, state: dict) -> None:
        """PromoBoard.on_change: a promo went on or off screen, or the settings changed. Sent to
        every /ws client as {"type": "promo"}; /overlay/promo.html draws it."""
        await self._ws_broadcast({"type": "promo", "data": state})

    async def _promo_chat(self, text: str) -> None:
        """PromoBoard.on_chat: post a promo line in every running chat (an announcement: no
        target platform, so _reply_targets sends it everywhere; replies.<platform> modes apply)."""
        from core.models import Platform
        try:
            plat = Platform(next(iter(self.adapters)))
        except (StopIteration, ValueError):
            plat = Platform.KICK
        await self.bus.publish_reply(ChatReply(platform=plat, message=text, source="promo"))

    def _promo_live_for(self):
        """PromoBoard.live_for: seconds the stream has been live (core/stream_state.py), or None
        when offline or dropped (the rotation only runs while really live)."""
        st = self.stream.status()
        if st.get("state") != "live":
            return None
        return float(st.get("length_sec") or 0)

    def _promo_busy(self) -> str:
        """PromoBoard.busy: what else is on screen now, so a rotation promo waits instead of
        covering it: an alert still playing, a highlighted message, or the end credits roll
        (Roll credits freezes the list, core/credits.py play.freeze)."""
        if time.time() < self._alert_until:
            return "alert"
        if self.highlights.current is not None:
            return "highlight"
        if self.credits.enabled and self.credits.play.get("freeze"):
            return "credits"
        return ""

    async def _send_highlight(self, state: dict) -> None:
        """HighlightBoard.on_change: the highlight on screen or its queue changed. Sent to every
        /ws client as {"type": "highlight"}: /overlay/highlight.html draws it, Stream Rooms makes
        that chatter's seat glow, the dashboard's Highlighted card follows it."""
        await self._ws_broadcast({"type": "highlight", "data": state})

    def _send_audience_looks(self, payload: dict) -> None:
        """AudienceLooks.on_change: the looks were saved; send them to every /ws client (Stream Rooms
        applies them). Called from sync code, so the send is scheduled on the running loop."""
        try:
            asyncio.get_running_loop().create_task(self._ws_broadcast({"type": "audience_looks", "data": payload}))
        except RuntimeError:
            pass        # no loop (tests calling from sync code): Stream Rooms gets them on its next connect


    async def _ws_broadcast(self, payload: dict) -> None:
        """Send to every overlay WebSocket (handed to plugins, reactions and chat games)."""
        if self.state.ws_manager:
            await self.state.ws_manager.broadcast(payload)

    async def _reaction_reply(self, event: ChatEvent, text: str) -> None:
        """A reaction's answer to the chatter who triggered it."""
        await self.bus.publish_reply(ChatReply(
            platform=event.platform,
            message=text,
            reply_to_user=event.user.display_name or event.user.username,
            reply_to_message_id=event.message_id,
            target_platform=event.platform,
            source="reaction",
        ))

    async def _reaction_say(self, text: str, platform: str | None = None) -> None:
        """A line from the game (Stream Rooms) posted through Core's reply path."""
        from core.models import Platform
        try:
            plat = Platform(platform) if platform else Platform(next(iter(self.adapters)))
        except (StopIteration, ValueError):
            plat = Platform.KICK
        await self.bus.publish_reply(ChatReply(platform=plat, message=text, source="game"))

    async def _on_reply(self, reply: ChatReply) -> None:
        """Every ChatReply from the EventBus (command answers, game lines, chat games, flags).

        Posting into the real chat can take a moment (a web request), so it runs in a task;
        ``_reply_lock`` keeps replies in the order they were made.
        """
        task = asyncio.create_task(self._deliver_reply(reply), name="chat-reply")
        self._reply_tasks.add(task)
        task.add_done_callback(self._reply_tasks.discard)

    def _reply_mode(self, platform: str) -> str:
        """Where replies for ``platform`` go, from ``replies.<platform>`` in config.yaml
        (Settings → Core + chat platforms → "Where Core's replies go"):

          auto     post into the platform's chat when signed in for it; the overlay only
                   when it can't (not signed in, or the platform refused the message)
          chat     post into chat only; nothing on the overlay even if posting fails
          overlay  never post; overlay only (how Core worked before it could post)
          both     post into chat and show on the overlay too
        """
        live = getattr(self.state, "config", None) or self.config
        mode = str(((live.get("replies") or {}).get(platform) or "auto")).lower().strip()
        return mode if mode in REPLY_MODES else "auto"

    def _reply_targets(self, reply: ChatReply) -> list[str]:
        """Platforms a reply is for: its ``target_platform``, or for an announcement (no
        target) every running platform, so a multistream's chats all get it."""
        if reply.target_platform is not None:
            return [reply.target_platform.value]
        running = [name for name in self.adapters]
        return running or [reply.platform.value]

    async def _post_reply(self, platform: str, reply: ChatReply) -> bool:
        """Try to post one reply into ``platform``'s real chat; True when the platform took it.
        Uses the adapter's ``can_send`` / ``send_message`` (adapters/kick.py, twitch.py,
        youtube.py). Never raises."""
        adapter = self.adapters.get(platform)
        if adapter is None:
            return False
        try:
            ok, why = adapter.can_send()
            if not ok:
                adapter.last_send_error = why
                log.debug("[%s] reply not posted: %s", platform, why)
                return False
            return bool(await adapter.send_message(
                reply.message,
                reply_to_message_id=reply.reply_to_message_id or "",
                reply_to_user=reply.reply_to_user or "",
            ))
        except Exception:
            log.exception("[%s] posting a reply failed", platform)
            return False

    async def _deliver_reply(self, reply: ChatReply) -> None:
        """Post the reply into each target platform's chat and/or show it on the overlay,
        following each platform's ``replies.<platform>`` mode (``_reply_mode``)."""
        async with self._reply_lock:
            posted: list[str] = []
            show = False
            for plat in self._reply_targets(reply):
                mode = self._reply_mode(plat)
                ok = False
                if mode != "overlay":
                    ok = await self._post_reply(plat, reply)
                    if ok:
                        posted.append(plat)
                # overlay: always for "overlay" / "both"; for "auto" only when posting failed
                if mode in ("overlay", "both") or (mode == "auto" and not ok):
                    show = True
            if posted:
                log.info("[core reply → %s chat] %s", ", ".join(posted), reply.message)
            if show:
                await self._show_reply(reply, posted_to_chat=bool(posted))
            elif not posted:
                log.info("[core reply, not shown: posting failed and the overlay is off] %s", reply.message)

    async def _show_reply(self, reply: ChatReply, posted_to_chat: bool = False) -> None:
        """Show a reply on Core's own screens: a Stream Core line on the chat overlay, plus a
        ``reply`` frame for /overlay/replies.html and the Stream Rooms reply screen. This is the
        fallback when the reply could not be posted into the platform's chat (``_deliver_reply``)."""
        payload = {
            "type": "chat",
            "data": {
                "platform": reply.platform.value,
                "message_id": f"sys-{reply.timestamp}",
                "message": reply.message,
                "timestamp": reply.timestamp,
                "is_system": True,
                "user": {
                    "id": "stream-core",
                    "username": "stream_core",
                    "display_name": "Stream Core",
                    "color": "#53fc18",
                    "is_mod": True,
                    "is_vip": False,
                    "is_subscriber": False,
                    "badges": ["system"],
                },
            },
        }
        self.recent_chat.append(payload["data"])
        if len(self.recent_chat) > self.recent_chat_max:
            del self.recent_chat[:-self.recent_chat_max]
        # the replies overlay and the Stream Rooms reply screen read this frame
        data = {
            "id": f"reply-{reply.timestamp}",
            "message": reply.message,
            "platform": reply.platform.value,
            "reply_to_user": reply.reply_to_user or "",
            "reply_to_message_id": reply.reply_to_message_id or "",
            "source": reply.source or "command",
            "timestamp": reply.timestamp,
            "posted_to_chat": posted_to_chat,   # also posted into a real chat ("both" mode)
        }
        self.recent_replies.append(data)
        if len(self.recent_replies) > self.recent_replies_max:
            del self.recent_replies[: -self.recent_replies_max]
        if self.state.ws_manager:
            try:
                await self.state.ws_manager.broadcast(payload)
                await self.state.ws_manager.broadcast({"type": "reply", "data": data})
            except Exception:
                log.exception("reply WS broadcast failed")
        log.info("[core reply on overlay] %s", reply.message)

    async def fire_alert(self, payload: dict) -> dict:
        """Admin test tab and adapters use this."""
        await self.bus.publish_alert(payload)
        return payload

    async def test_command(
        self,
        message: str,
        *,
        username: str = "TestAdmin",
        display_name: str = "",
        platform: str = "kick",
        is_mod: bool = False,
        is_admin: bool = True,
        is_subscriber: bool = False,
        dry_run: bool = True,
    ) -> dict:
        """
        Admin test bench: run a chat command through the real router.

        dry_run=True  → parse + permission + template only (no game.execute)
        dry_run=False → same path as live chat (publish_execute / core handlers)
        """
        from core.models import ChatEvent, ChatUser, Platform

        plat_raw = (platform or "kick").lower().strip()
        try:
            plat = Platform(plat_raw)
        except ValueError:
            plat = Platform.KICK
            plat_raw = "kick"

        user = ChatUser(
            platform=plat,
            id=f"admin-test-{username}",
            username=(username or "TestAdmin").lower().strip(),
            display_name=display_name or username or "TestAdmin",
            is_mod=bool(is_mod or is_admin),
            is_vip=False,
            is_subscriber=bool(is_subscriber),
            badges=["admin"] if is_admin else (["mod"] if is_mod else []),
        )
        # PermissionManager uses config admin/mod sets + temp permits (mod only).
        # For admin tests, temporarily insert into the admin set.
        # Keys are platform-scoped (see core/permissions.py), so use the
        # platform:id key — works for YouTube too.
        test_key = f"{plat_raw}:{user.id}".lower()
        added_admin = False
        if is_admin and test_key not in self.perms.admins:
            self.perms.admins.add(test_key)
            added_admin = True
        elif is_mod and not is_admin:
            self.perms.grant_temp(test_key, 5)

        event = ChatEvent(
            platform=plat,
            user=user,
            message=(message or "").strip(),
            message_id=f"admin-test-{time.time()}",
        )

        # The temporary admin right stays until the command has RUN, not just been routed (Stream Core audit #6):
        # a core handler such as credit_set checks it again, so with credits.command_permission: admin the test
        # said "no permission" while real chat worked. Removed in the finally below on every way out.
        try:
            is_cmd = self.router.parse_message(event)
            if not is_cmd:
                return {
                    "ok": False,
                    "stage": "parse",
                    "error": "not a command (missing prefix or empty)",
                    "prefix": self.router.prefix,
                    "message": event.message,
                }

            req, reason = self.router.try_execute(event)
            if req is None:
                return {
                    "ok": False,
                    "stage": "router",
                    "error": reason or "rejected",
                    "command_name": event.command_name,
                    "args": event.args,
                    "message": event.message,
                }

            cmd_def = self.router.find(req.command_name)
            handler = (cmd_def.handler if cmd_def else "game") or "game"
            group = (cmd_def.group if cmd_def else "") or "core"

            result: dict = {
                "ok": True,
                "stage": "dry_run" if dry_run else "execute",
                "dry_run": dry_run,
                "command_name": req.command_name,
                "args": list(req.args),
                "qty": req.qty,
                "template": req.template,
                "special": req.special,
                "group": group,
                "handler": handler,
                "permission": (cmd_def.permission.value if cmd_def else "public"),
                "message": event.message,
                "user": user.username,
                "platform": plat_raw,
            }

            if dry_run:
                result["note"] = "Dry run — template rendered, game not called"
                return result

            # Live path
            if handler == "core":
                await self._handle_core_command(event, req, cmd_def)
                result["executed"] = {"handler": "core", "success": True}
                return result

            # Fan-out same as _on_execute so we can capture per-game results
            targets = list(self.games.items())
            if group and group in self.games:
                targets = [(group, self.games[group])]

            if not targets:
                result["ok"] = False
                result["error"] = f"no game integration running for group '{group}'"
                result["executed"] = {}
                return result

            executed = {}
            any_ok = False
            for name, game in targets:
                try:
                    game_result = await game.execute(req)
                    executed[name] = game_result
                    if game_result.get("success"):
                        any_ok = True
                        self.metrics.record_command()
                except Exception as e:
                    log.exception("[%s] test execute error", name)
                    executed[name] = {"success": False, "error": str(e)}

            result["executed"] = executed
            result["ok"] = any_ok
            if not any_ok:
                result["error"] = "all game targets failed or returned success=false"
            return result
        finally:
            if added_admin:
                self.perms.admins.discard(test_key)

    async def test_metrics(
        self,
        *,
        viewers: int = 42,
        cpm: float = 5.0,
        command_rate: float = 1.0,
        power_level: int = 8,
    ) -> dict:
        """
        Push a synthetic MetricsSnapshot to every game integration and overlays.
        Useful for testing Chat Dynamo / power level without live chat volume.
        """
        from core.models import MetricsSnapshot

        power_level = max(0, min(15, int(power_level)))
        snap = MetricsSnapshot(
            viewers=int(viewers),
            viewers_by_platform={"test": int(viewers)},
            cpm=float(cpm),
            command_rate=float(command_rate),
            power_level=power_level,
        )
        # Seed aggregator so Status / overlay build_state stay consistent
        if self.metrics:
            try:
                self.metrics.set_viewers("test", int(viewers))
            except Exception:
                pass

        await self.bus.publish_metrics(snap)
        return {
            "ok": True,
            "metrics": snap.to_dict(),
            "games_notified": list(self.games.keys()),
        }

    async def _on_flagged_chat(self, event: ChatEvent, flagged: dict, keep: bool = False) -> None:
        """A red-flagged chatter: saved in the chat log (when it is on), shown nowhere, no points."""
        self.router.parse_message(event)      # marks is_command for the log
        try:
            self.store.submit_chat(event, award=False, flagged=True, keep=keep)
        except Exception:
            log.exception("store.submit_chat failed")
        await self._note_paid_chat(event, "", flagged=True)   # money is never missed
        # The streamer's own chat windows (dashboard / phone) still show the line, marked 🚩;
        # it can't be highlighted (core/highlights.py)
        u = event.user
        self.highlights.note_chat({
            "platform": event.platform.value, "message_id": event.message_id,
            "message": event.message, "timestamp": event.timestamp, "emotes": list(event.emotes or []),
            "user": {"id": u.id, "username": u.username, "display_name": u.display_name, "color": u.color},
        }, flagged=True)
        if flagged.get("new"):
            u = event.user
            await self.hide_flagged(event.platform.value, str(u.id or ""), u.username, u.display_name)

    async def _flag_actions(self, event: ChatEvent, hits: list, hidden: bool = False) -> None:
        """Run what each custom flag that went off is set to do (core/chat_flags.py). A chatter
        who is red-flagged (``hidden``) gets nothing on screen or in chat and no points; the
        flag still tells game plugins, and their lines are still saved."""
        from core.reactions import fmt
        u = event.user
        plat = event.platform.value
        name = u.display_name or u.username or "Someone"
        for hit in hits:
            flag = hit["flag"]
            ctx = {"name": name, "user": u.username or name, "phrase": hit["phrase"], "flag": flag.name,
                   "message": (event.message or "")[:300], "platform": plat}
            payload = {
                "flag": {"id": flag.id, "name": flag.name},
                "first": bool(hit["first"]),
                "phrase": hit["phrase"],
                "platform": plat,
                "message": event.message or "",
                "message_id": event.message_id,
                "user": {"id": u.id, "username": u.username, "display_name": u.display_name,
                         "is_mod": u.is_mod, "is_subscriber": u.is_subscriber},
                "hidden": hidden,
                "timestamp": event.timestamp,
            }
            # Stream events window: every custom flag hit, whether or not plugins are told
            self.bus.note("flag", f"{flag.name}: {u.display_name or u.username} said \"{hit['phrase']}\"", plat)
            if flag.notify:
                await self.bus.publish_flag(payload)
                for game in list(self.games.values()):
                    if hasattr(game, "on_flag"):
                        try:
                            await game.on_flag(payload)
                        except Exception:
                            log.exception("game on_flag error")
                if not hidden and self.state.ws_manager:
                    try:
                        await self.state.ws_manager.broadcast({"type": "chat_flag", "data": payload})
                    except Exception:
                        log.exception("chat_flag WS broadcast failed")
            if hidden:
                continue
            if flag.points:
                try:
                    uid = await self.store.get_or_create_user(plat, u.id, u.username, u.display_name)
                    await self.store.adjust_points(uid, int(flag.points), reason=f"flag: {flag.name}", source="flag")
                except Exception:
                    log.exception("flag points failed")
            if flag.alert:
                try:
                    alert = build_alert(kind="flag", username=u.username or name, display_name=name,
                                        platform=plat, message=event.message or "", item=hit["phrase"])
                    text = fmt(flag.alert_text, **ctx).strip()
                    if text:
                        alert["headline"] = text
                    alert["title"] = flag.name
                    alert["flag"] = flag.id
                    alert["source"] = "flag"
                    await self.bus.publish_alert(alert)
                except Exception:
                    log.exception("flag alert failed")
            if flag.reply:
                text = fmt(flag.reply, **ctx).strip()
                if text:
                    await self.bus.publish_reply(ChatReply(
                        platform=event.platform, message=text, reply_to_user=name,
                        reply_to_message_id=event.message_id, target_platform=event.platform, source="flag",
                    ))
            if flag.reaction:
                await self._flag_reaction(flag.reaction, event)
            if flag.command:
                await self._flag_command(fmt(flag.command, **{**ctx, "user": _cmd_word(u.username or name),
                                                               "name": _cmd_word(name)}), event)

    async def _flag_command(self, text: str, event: ChatEvent) -> None:
        """Run a flag's chat command through the real router, as the streamer would (admin
        rights, the chatter's name), so game commands and Core commands both work."""
        text = text.strip()
        if not text:
            return
        if not text.startswith(self.router.prefix):
            text = self.router.prefix + text
        u = event.user
        try:
            res = await self.test_command(text, username=u.username or u.display_name or "someone",
                                          display_name=u.display_name or u.username or "",
                                          platform=event.platform.value, is_admin=True, dry_run=False)
            if not res.get("ok"):
                log.info("Flag command %r not run: %s", text, res.get("error") or res.get("stage"))
        except Exception:
            log.exception("flag command failed")

    async def _flag_reaction(self, reaction_id: str, event: ChatEvent) -> None:
        """Play a reaction for a flag: free, whoever the chatter is, its cooldowns still apply."""
        try:
            entry = next((e for e in self.reactions.cfg["entries"] if e["id"] == reaction_id), None)
            if entry is None:
                log.info("Flag reaction %r not found (renamed or deleted on the Reactions page?)", reaction_id)
                return
            entry = {**entry, "enabled": True, "permission": "public", "require": [], "cost": 0}
            # "emoji" keeps it quiet: no chat answer when a cooldown says no
            await self.reactions.fire(entry, event, target_words=[], count=1, via="emoji", free=True)
        except Exception:
            log.exception("flag reaction failed")

    def _is_staff(self, platform: str, user_id: str, username: str) -> bool:
        """Core's own admins/mods (permissions in config) or the streamer's channel, by
        account or name: what "Check past chat" can tell without the live chat badges."""
        try:
            user = ChatUser(platform=Platform(platform), id=str(user_id or ""), username=str(username or ""))
        except ValueError:
            return False
        if self.perms.is_admin(user) or (self.perms.identity_keys(user) & self.perms.mods):
            return True
        live = getattr(self.state, "config", None) or self.config
        name = str(username or "").lower().strip()
        for plat, field in (("kick", "channel_slug"), ("twitch", "channel")):
            own = str((live.get(plat) or {}).get(field) or "").lower().strip()
            if platform == plat and name and own == name and not own.startswith("your_"):
                return True
        return False

    async def hide_flagged(self, platform: str, user_id: str, username: str, display_name: str = "") -> int:
        """Someone was just red-flagged: take their lines off the chat overlay and Stream Rooms
        (``chat_user_hidden``), out of the catch-up history and out of the credits. Returns how
        many recent lines went."""
        gone = matching_recent(self.recent_chat, platform, user_id, username, display_name)
        for item in gone:
            self.recent_chat.remove(item)
        # off the highlight overlay and its queue too, and marked 🚩 in the chat windows
        on_screen = self.highlights.current
        before = (on_screen, len(self.highlights.queue))
        self.highlights.forget_user(platform, user_id, username)
        if before != (self.highlights.current, len(self.highlights.queue)):
            await self.highlights.changed()
        try:
            if self.credits.forget(platform, username, display_name) and self.state.ws_manager:
                self.state.ws_manager.push_roster(self.credits.snapshot)
        except Exception:
            log.exception("credits forget failed")
        if self.state.ws_manager:
            try:
                await self.state.ws_manager.broadcast({"type": "chat_user_hidden", "data": {
                    "platform": platform, "id": user_id, "username": username,
                    "display_name": display_name or username}})
            except Exception:
                log.exception("chat_user_hidden WS broadcast failed")
        return len(gone)

    async def _on_chat_removed(self, payload: dict) -> None:
        """The platform took chat away: drop it from the catch-up history and tell the overlays
        (``chat_removed``: platform + message_id, or user_id / username, or all)."""
        plat = str(payload.get("platform") or "")
        mid = str(payload.get("message_id") or "")
        uid = str(payload.get("user_id") or "")
        name = str(payload.get("username") or "")
        if payload.get("all"):
            gone = [i for i in self.recent_chat if i.get("platform") == plat]
        elif mid:
            gone = [i for i in self.recent_chat if i.get("platform") == plat and str(i.get("message_id") or "") == mid]
        else:
            gone = matching_recent(self.recent_chat, plat, uid, name)
        for item in gone:
            self.recent_chat.remove(item)
        if self.state.ws_manager:
            try:
                await self.state.ws_manager.broadcast({"type": "chat_removed", "data": payload})
            except Exception:
                log.exception("chat_removed WS broadcast failed")

    async def _on_user_update(self, payload: dict) -> None:
        """{"platform", "id", "username", "profile_image_url"} → WS ``type:user_update``.
        Core adds ``avatar_local`` (its own copy) and drops hidden chatters' pictures."""
        plat = str(payload.get("platform") or "")
        uid = str(payload.get("id") or "")
        await self.apply_avatar_settings()
        if self.avatars.is_hidden(plat, str(payload.get("username") or ""), str(payload.get("display_name") or "")):
            return
        payload["avatar_local"] = self.avatars.local_url(plat, uid)
        self.avatars.note(plat, uid, str(payload.get("profile_image_url") or ""),
                          str(payload.get("username") or ""), str(payload.get("display_name") or ""),
                          on_ready=self._avatar_ready)
        await self._send_user_update(payload)

    async def _send_user_update(self, payload: dict) -> None:
        """Patch the picture into the catch-up history and broadcast ``user_update``."""
        plat = payload.get("platform")
        uid = str(payload.get("id") or "")
        for item in self.recent_chat:
            user = item.get("user") or {}
            if item.get("platform") == plat and str(user.get("id") or "") == uid:
                for k in ("profile_image_url", "avatar_local"):
                    if k in payload:
                        user[k] = payload.get(k)
        if self.state.ws_manager:
            try:
                await self.state.ws_manager.broadcast({"type": "user_update", "data": payload})
            except Exception:
                log.exception("user_update WS broadcast failed")

    async def _avatar_ready(self, platform: str, user_id: str, local: str) -> None:
        """Core saved a chatter's picture: overlays and Stream Rooms switch to the local copy."""
        info = self.avatars.entry(platform, user_id)
        await self._send_user_update({"platform": platform, "id": user_id, "username": info.get("login") or "",
                                      "profile_image_url": info.get("url") or "", "avatar_local": local})

    async def import_avatar_hide(self, names: list) -> int:
        """Stream Rooms hands over its "hide pictures for" names: add the new ones to
        ``avatars.hide`` in config.yaml (merge, nothing removed). Returns how many were new."""
        from core.avatar_store import parse_hide
        from core.config import save_config

        try:
            cfg = load_config()         # merge into what is on disk, like every config save
        except Exception:
            cfg = copy.deepcopy(getattr(self.state, "config", None) or self.config)
        section = dict(cfg.get("avatars") or {})
        have = list(section.get("hide") or [])
        known = set(parse_hide(have))
        added = 0
        for p, n in parse_hide(names[:500] if isinstance(names, list) else []):
            if (p, n) in known or ("", n) in known:
                continue
            have.append(f"{p}:{n}" if p else n)
            known.add((p, n))
            added += 1
        if not added:
            return 0
        section["hide"] = have
        cfg["avatars"] = section
        self.state.config = cfg
        try:
            save_config(cfg)
        except Exception:
            log.exception("could not save avatars.hide")
        log.info("Added %d name(s) from Stream Rooms to the picture hide list", added)
        await self.apply_avatar_settings()
        return added

    async def apply_avatar_settings(self) -> None:
        """Follow ``avatars:`` in config (admin save, hand edit). Chatters who just went on the
        hide list lose their picture everywhere right away."""
        cfg = (getattr(self.state, "config", None) or self.config).get("avatars") or {}
        if cfg == self._avatars_cfg:
            return
        before = set(self.avatars.hide_list)
        self.avatars.configure(cfg)
        self._avatars_cfg = copy.deepcopy(cfg)
        if set(self.avatars.hide_list) - before:
            for u in self.avatars.known_users():
                if self.avatars.is_hidden(u["platform"], u["login"], u["name"]):
                    await self._send_user_update({"platform": u["platform"], "id": u["id"], "hidden": True,
                                                  "profile_image_url": "", "avatar_local": ""})

    async def _on_alert(self, payload: dict) -> None:
        """Every alert (EventBus ``on_alert``): Paid list row, points, overlay broadcast, credits tag.

        ``source`` says where it came from: "platform" (an adapter), "chat" (paid chat line),
        "flag", or none / ``is_test`` for the dashboard's alert test.
        """
        hidden = not payload.get("is_test") and self.red_flags.hides(
            str(payload.get("platform") or ""), "", str(payload.get("username") or ""))
        # Stream events window: the alert's own headline ("nightowl subscribed for 3 months")
        self.bus.note("alert", (payload.get("headline") or payload.get("kind") or "alert")
                      + (" (test)" if payload.get("is_test") else "")
                      + (" (hidden: red-flagged)" if hidden else ""), str(payload.get("platform") or ""))
        if (payload.get("source") == "platform" and not payload.get("is_test")
                and payload.get("kind") in PAID_ALERT_KINDS):
            # subs, gifted subs, KICKs, Twitch power-ups ... (paid chat is listed from the chat line instead)
            kind = payload.get("kind") or ""
            priced = kind in PRICED_ALERT_KINDS
            item = payload.get("item") or ""
            if kind == "hypetrain" and payload.get("level"):
                item = f"{item} level {payload['level']}"
            await self.paid.add(
                platform=payload.get("platform") or "", kind=kind,
                user_id=payload.get("user_id") or "", username=payload.get("username") or "",
                display_name=payload.get("display_name") or "", message=payload.get("message") or "",
                amount=payload.get("amount") if priced else None,
                currency=(payload.get("currency") or "") if priced else "",
                qty=payload.get("qty"), months=payload.get("months"), item=item,
                image_url=payload.get("image") or "", message_id=payload.get("event_id") or "", flagged=hidden,
            )
        if hidden:
            log.info("[alert/%s] hidden: %s is red-flagged", payload.get("kind"), payload.get("username"))
            return
        if payload.get("source") == "platform":
            # Sub / resub / gift from an adapter: adapters don't see overlay settings.
            ov = self.config.get("overlay") or {}
            payload["duration_ms"] = max(1500, min(30000, int(ov.get("alert_duration_ms") or 6000)))
            await self._award_alert_points(payload)
        elif payload.get("source") == "chat" and payload.get("kind") == "jewels":
            # a YouTube gift arrives as a chat line; its alert is where the gifter gets points
            await self._award_alert_points(payload)
        # Text-to-speech: queue this alert's voice when its trigger is on; "tts" tells the alerts
        # overlay to keep the alert up until the voice has played (or wait_ms has passed)
        try:
            voice = self.tts.on_alert(payload)
        except Exception:
            log.exception("tts alert failed")
            voice = None
        if voice:
            payload["tts"] = voice
        # Merch & sponsors: the promo rotation waits while this alert plays, and holds off a few
        # minutes after a big one (raid, gift bomb, big paid message; core/promos.py is_big_alert)
        try:
            self._alert_until = max(self._alert_until, time.time() + float(payload.get("duration_ms") or 6000) / 1000.0)
            self.promos.note_alert(payload)
        except Exception:
            log.exception("promo alert note failed")
        self.recent_alerts.append(payload)
        if len(self.recent_alerts) > self.recent_alerts_max:
            del self.recent_alerts[: -self.recent_alerts_max]
        self.state.recent_alerts = self.recent_alerts
        if self.state.ws_manager:
            try:
                await self.state.ws_manager.broadcast({"type": "alert", "data": payload})
            except Exception:
                log.exception("alert WS broadcast failed")
        tag = "TEST" if payload.get("is_test") else payload.get("kind")
        log.info("[alert/%s] %s", tag, payload.get("headline"))
        try:
            # companion bot: raids, gifts, tips ... for phone pings (never tests or follows)
            self.companion.alert(payload)
        except Exception:
            log.exception("companion alert failed")
        try:
            self.credits.note_alert(
                payload.get("kind") or "",
                payload.get("platform") or "",
                payload.get("username") or "",
            )
        except Exception:
            log.exception("credits alert tag failed")

    async def _award_alert_points(self, payload: dict) -> None:
        """Points for a real sub / resub / follow / gift (never Alert-test ones).

        `points.sub_points` per sub or resub (YouTube new member and member milestone too),
        `points.follow_points` once per viewer, `points.gift_points` to the gifter for each
        sub or membership gifted, `points.jewels_points` per YouTube gift bought with Jewels
        (default 0 = none). Sets `points_awarded`.
        """
        self._sync_live_config()
        pts = self.config.get("points") or {}
        if not pts.get("enabled") or payload.get("is_test"):
            return
        kind = payload.get("kind") or ""

        def amount(key: str) -> int:
            """``points.<key>`` as a whole number >= 0 (default from DEFAULTS)."""
            try:
                return max(0, int(pts.get(key, DEFAULTS["points"][key])))
            except (TypeError, ValueError):
                return 0

        once = False
        if kind in ("subscribe", "resub"):
            delta, reason = amount("sub_points"), "subscribed"
        elif kind in ("member", "member_milestone"):
            delta, reason = amount("sub_points"), "became a member" if kind == "member" else "member milestone"
        elif kind == "follow":
            delta, reason, once = amount("follow_points"), "followed", True
        elif kind in ("gift", "member_gift"):
            qty = max(1, int(payload.get("qty") or 1))
            what = "membership(s)" if kind == "member_gift" else "sub(s)"
            delta, reason = amount("gift_points") * qty, f"gifted {qty} {what}"
        elif kind == "jewels":
            delta, reason = amount("jewels_points"), "sent " + (payload.get("item") or "a gift")
        else:
            return
        try:
            res = await self.store.award_for_alert(
                payload.get("platform") or "",
                payload.get("user_id") or "",
                payload.get("username") or "",
                payload.get("display_name") or "",
                delta,
                reason,
                kind,
                once=once,
            )
        except Exception:
            log.exception("alert points failed")
            return
        if res:
            payload["points_awarded"] = res["delta"]
            log.info("points +%s → %s (%s, bal %s)", res["delta"], payload.get("display_name"), reason, res["balance"])

    async def _note_paid_chat(self, event: ChatEvent, avatar: str = "", flagged: bool = False) -> None:
        """A paid chat line (or a bits power-up) → a row on the Paid list."""
        kind = event.paid_kind if event.is_paid else None
        item = event.paid_label or ""
        if not kind and event.platform == Platform.TWITCH and event.highlight in POWERUP_KINDS:
            if twitch_bits_live():
                return          # EventSub lists this power-up with its bits instead
            kind = "powerup"
            item = "Gigantified emote" if event.highlight == "gigantified" else "Message effect"
        if not kind and event.is_paid:
            kind = {"youtube": "superchat", "twitch": "bits", "kick": "kicks"}.get(event.platform.value, "donation")
        if not kind:
            return
        message, amount_text = split_amount_prefix(event.message)
        if kind in ("supersticker", "jewels"):
            # the sticker / gift is drawn from its :name: token; the list shows it as a picture
            message = message.replace(":" + item + ":", "").strip() if item else message
            if kind == "jewels" and message.lower().startswith("sent "):
                message = ""
        u = event.user
        await self.paid.add(
            platform=event.platform.value, kind=kind, user_id=str(u.id or ""), username=u.username,
            display_name=u.display_name, message=message, amount=event.paid_amount,
            currency=event.paid_currency or "", amount_text=amount_text, item=item,
            image_url=event.paid_image or "", avatar_url=avatar or u.profile_image_url or "",
            message_id=event.message_id or "", flagged=flagged, when=event.timestamp,
        )

    async def _alert_from_paid_chat(self, event: ChatEvent) -> None:
        """Turn Super Chat / Super Sticker / Jewels gift / bits into an overlay alert (same pipeline as tests)."""
        plat = event.platform.value
        kind = event.paid_kind or ("superchat" if plat == "youtube" else "bits" if plat == "twitch" else "donation")
        if kind not in ("superchat", "supersticker", "jewels", "bits", "kicks", "donation"):
            kind = "donation"
        currency = event.paid_currency or ("bits" if kind == "bits" else "")
        message, amount_text = split_amount_prefix(event.message)
        if event.paid_label:
            message = message.replace(":" + event.paid_label + ":", "").strip()
        if kind == "jewels":
            message = ""
        ov = self.config.get("overlay") or {}
        try:
            payload = build_alert(
                kind=kind,
                username=event.user.username,
                display_name=event.user.display_name,
                platform=plat,
                # a currency Core can't name: show YouTube's own text ("₦500.00") instead
                amount=event.paid_amount if (currency or not amount_text) else None,
                currency=currency,
                amount_text=amount_text,
                message=message,
                duration_ms=int(ov.get("alert_duration_ms") or 6000),
                is_test=False,
                item=event.paid_label or "",
                image=event.paid_image or "",
            )
        except ValueError:
            return
        payload["source"] = "chat"
        uid = str(event.user.id or "")
        if kind == "jewels" and uid.lower() == event.user.username:
            uid = ""        # no channel id on this gift: let points find the chatter by name
        payload["user_id"] = uid
        await self.bus.publish_alert(payload)

    async def _on_execute(self, req: ExecuteRequest) -> None:
        """A game command passed the router: queue it for the plugin owning its group (else every game).

        Called through the EventBus from _on_chat, so it must not wait for a bridge: a slow or
        unreachable bridge used to hold that platform's whole chat for up to 4 s per command
        (helper scan 2026-12-17). Each game has its own line and worker (_game_queue /
        _game_worker), so commands for one game still run in the order chat sent them, and a slow
        game never holds up another. The dashboard's command tester (test_command) still calls
        game.execute directly, because it shows the answer.
        """
        # Fan-out to every registered game integration that claims this command group
        cmd_def = self.router.find(req.command_name)
        group = (cmd_def.group if cmd_def else "") or ""
        targets = list(self.games.items())
        if group and group in self.games:
            targets = [(group, self.games[group])]

        if not targets:
            log.warning("No game integration for command %s (group=%s)", req.command_name, group)
            return

        for name, game in targets:
            try:
                self._game_queue(name).put_nowait((game, req))
            except asyncio.QueueFull:
                log.warning("[%s] %d commands already waiting, dropped %s", name, GAME_QUEUE_MAX, req.command_name)
                self.bus.note("error", f"{name}: too many commands waiting for the game, "
                                       f"{req.command_name} dropped")

    def _game_queue(self, name: str) -> "asyncio.Queue":
        """The waiting line for game ``name``, starting its worker the first time (needs the running loop).

        Lines and workers live in ``self._game_queues`` / ``self._game_workers``; stop() cancels the
        workers before it stops the games (what is still waiting is dropped then).
        """
        queues = self.__dict__.setdefault("_game_queues", {})
        workers = self.__dict__.setdefault("_game_workers", {})
        q = queues.get(name)
        if q is None:
            q = queues[name] = asyncio.Queue(maxsize=GAME_QUEUE_MAX)
            workers[name] = asyncio.create_task(self._game_worker(name, q), name=f"game-commands-{name}")
        return q

    async def _game_worker(self, name: str, q: "asyncio.Queue") -> None:
        """Send game ``name``'s queued commands to its plugin one at a time, oldest first."""
        while True:
            game, req = await q.get()
            try:
                await self._run_game_command(name, game, req)
            finally:
                q.task_done()

    async def _run_game_command(self, name: str, game, req: ExecuteRequest) -> None:
        """One command to one game (from _game_worker): count it, note a failure in Stream events and
        post the game's reply, if it sent one. Never raises."""
        try:
            result = await game.execute(req)
            if result.get("success"):
                self.metrics.record_command()
                log.info("[%s] executed %s", name, req.command_name)
            else:
                log.warning("[%s] execute failed: %s", name, result.get("error"))
                self.bus.note("error", f"{name}: {req.command_name} failed: {result.get('error') or 'no reason given'}")
            reply_text = result.get("reply") if isinstance(result, dict) else None
            if reply_text:
                await self.bus.publish_reply(ChatReply(
                    platform=req.platform,
                    message=str(reply_text),
                    reply_to_user=(req.user.display_name or req.user.username) if req.user else "",
                    target_platform=req.platform,
                ))
        except Exception:
            log.exception("[%s] execute error", name)

    async def _on_metrics(self, snap) -> None:
        """Every metrics snapshot (each 2 s): to each game, then a full ``update`` to the overlays."""
        for game in self.games.values():
            try:
                await game.on_metrics(snap)
            except Exception:
                log.exception("game on_metrics error")

        # Push rich update to connected WebSocket clients (overlays)
        if self.state.ws_manager:
            if getattr(self.state, "build_state", None):
                try:
                    payload = await self.state.build_state()
                    await self.state.ws_manager.broadcast(payload)
                    return
                except Exception:
                    log.exception("build_state for WS failed")
            # fallback
            await self.state.ws_manager.broadcast({
                "type": "update",
                "metrics": {
                    "viewers": snap.viewers,
                    "cpm": snap.cpm,
                    "powerLevel": snap.power_level,
                },
                "stats": {},
            })

    # ------------------------------------------------------------------
    # Stream start / end + companion bot (core/stream_state.py, core/companion_link.py)
    # ------------------------------------------------------------------

    def _stream_changed(self, change: dict) -> None:
        """StreamState listener: Stream events line, new credits session on a start (when
        credits.auto_session is on), and a ``stream_state`` /ws frame for the dashboard."""
        event = change.get("event")
        names = ", ".join(p.title() for p in change.get("platforms") or [])
        if event == "started":
            self.bus.note("stream", f"Stream started ({names or 'live'})")
            auto = bool(((self.state.config or self.config).get("credits") or {}).get("auto_session"))
            if auto:
                try:
                    self.credits.reset()
                    self.bus.note("stream", "New credits session (Start a new session when I go live)")
                    if self.state.ws_manager:
                        self.state.ws_manager.push_roster(self.credits.snapshot)
                except Exception:
                    log.exception("credits auto session failed")
        elif event == "dropped":
            mins = round((self.stream.grace_sec or 0) / 60)
            self.bus.note("stream", f"Every platform is offline; the stream ends if none is back in {mins} min")
        elif event == "resumed":
            self.bus.note("stream", f"Back live ({names}); same stream")
        elif event == "ended":
            mins = int(change.get("length_sec") or 0) // 60
            self.bus.note("stream", f"Stream ended after {mins // 60} h {mins % 60} min")
        mgr = self.state.ws_manager
        if mgr:
            try:
                asyncio.get_running_loop().create_task(
                    mgr.broadcast({"type": "stream_state", "data": self.stream.status()}))
            except RuntimeError:
                pass        # no running loop (tests driving StreamState by hand)

    async def _twitch_clip(self) -> tuple[str, str]:
        """core/chat_moments.py: a Twitch clip of the last ~30 s (adapters/twitch.py create_clip)."""
        ad = (self.adapters or {}).get("twitch")
        if ad is None or not hasattr(ad, "create_clip"):
            return "", "Twitch is off in Core"
        return await ad.create_clip()

    def _companion_heartbeat(self) -> dict:
        """What the companion bot gets every heartbeat (core/companion_link.py)."""
        snap = self.metrics.snapshot()
        platforms = {}
        for name, ad in (self.adapters or {}).items():
            try:
                platforms[name] = bool(getattr(ad, "connected", False))
            except Exception:
                platforms[name] = False
        return {"stream": self.stream.status(), "viewers": snap.viewers,
                "viewers_by_platform": snap.viewers_by_platform, "cpm": snap.cpm,
                "credits": len(self.credits.chatters), "chat_connected": platforms}

    async def _companion_snapshot(self) -> dict:
        """Points leaderboard (top 500) and video request queue, for the companion's /points and
        /queue while this PC is off. Each part only when its companion.send_* switch is on."""
        from core.companion_link import read_settings as companion_settings
        s = companion_settings(self.state.config or self.config)
        out: dict = {}
        if s["send_points"] and ((self.state.config or self.config).get("points") or {}).get("enabled", True):
            try:
                rows = await self.store.list_users(limit=500)
                out["points"] = [{"name": r.get("display_name") or "", "points": int(r.get("points") or 0),
                                  "accounts": r.get("accounts") or ""} for r in rows]
            except Exception:
                log.exception("companion points snapshot failed")
        if s["send_queue"]:
            try:
                ps = self.video_requests.player_state()
                out["queue"] = {"now": ps.get("now"), "up_next": ps.get("up_next") or [],
                                "pending": len(self.video_requests.waiting("pending"))}
            except Exception:
                log.exception("companion queue snapshot failed")
        return out

    async def _metrics_loop(self) -> None:
        """Publish a metrics snapshot every 2 seconds."""
        while not self._stop.is_set():
            snap = self.metrics.snapshot()
            await self.bus.publish_metrics(snap)
            # stream start / end: "still live" note once a minute, and the end after a long drop
            self.stream.tick()
            try:
                await self.moments.tick()           # chat moments for the companion bot's recap
            except Exception:
                log.exception("chat moments check failed")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                pass


def mask_token(token: str) -> str:
    """Enough of the token to tell which one it is, not enough to use it."""
    token = str(token or "")
    return (token[:4] + "…") if len(token) > 4 else "…"


def dashboard_link(host: str, port: int) -> str:
    """Dashboard URL that signs in by itself: ``/admin/#signin``. Holds NO token.

    The page (admin.js tokenFromLink) sees ``#signin``, drops it from the address and asks Core for
    the token through POST /api/admin/sign-in-here, which only answers Core's own page on this PC
    (core/dashboard_signin.sign_in_here_problem). Older links carried ``#token=<the token>``, and the
    browser kept that in its history and address-bar suggestions (helper scan 2026-12-17); admin.js
    still accepts such old links. ``host`` is Core's bind address (core.host); 0.0.0.0 / :: become
    127.0.0.1 because sign-in-here only works on a loopback address anyway.
    """
    shown = "127.0.0.1" if host in ("", "0.0.0.0", "::") else host
    return f"http://{shown}:{port}/admin/#signin"


def announce_dashboard(config: dict, host: str, port: int) -> str:
    """Log the dashboard address (never the whole token) and save the sign-in shortcuts.

    data/Open dashboard.url, and "Open Stream Core dashboard.url" beside START Stream Core.bat when
    Core sits in the workshop folder (core/dashboard_signin.write_shortcuts), open the dashboard
    already signed in: the link is dashboard_link()'s ``#signin`` one, so neither the shortcut files
    nor the browser history hold the token. Returns that link, or "" without a token (then there is
    nothing to sign in with and _run opens nothing).
    """
    from core.dashboard_signin import write_shortcuts

    cfg_token = (config.get("points") or {}).get("admin_token")
    token = resolve_admin_token(config, ROOT)
    if not token:
        log.error("No usable admin token — set points.admin_token in config.yaml")
        return ""
    link = dashboard_link(host, port)
    where = "points.admin_token in config.yaml" if not is_placeholder_token(cfg_token) else "data/admin_token.txt"
    written = write_shortcuts(ROOT, link)
    if written:
        # the one people find first: the workshop folder's, else the data folder's
        saved = f'double-click "{written[-1]}" to open it signed in'
    else:
        saved = 'press "Sign in on this PC" on the page, or paste the admin token'
    log.warning(
        "Admin dashboard: %s — %s (token %s, full token in %s).",
        link.split("#", 1)[0], saved, mask_token(token), where,
    )
    return link


def install_stop_signals(loop: asyncio.AbstractEventLoop, stop_event: asyncio.Event) -> str:
    """Make Ctrl+C (and SIGTERM / Ctrl+Break) set ``stop_event``, so _run's shutdown runs.

    Called once by _run. Returns "loop" or "signal" (which way was used; for tests).

    Linux / Mac: loop.add_signal_handler. Windows has no add_signal_handler, and the old code just
    skipped it there, so Ctrl+C reached asyncio's own handler, which cancels _run in the middle:
    core.stop() never ran, queued chat lines and points were dropped and nothing was closed (helper
    scan 2026-12-17; the likely cause of the crash on quit). On Windows a plain signal.signal
    handler hands the stop to the loop instead (call_soon_threadsafe). A SECOND Ctrl+C puts Python's
    default handler back first, so pressing it again still breaks out if the shutdown hangs.
    """
    def _signal_handler():
        log.info("Shutdown signal received")
        stop_event.set()

    try:
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, _signal_handler)
        return "loop"
    except NotImplementedError:
        pass   # Windows (ProactorEventLoop)

    def _on_signal(signum, _frame):
        # the next Ctrl+C is Python's again: KeyboardInterrupt, which _run's finally still survives
        signal.signal(signal.SIGINT, signal.default_int_handler)
        loop.call_soon_threadsafe(_signal_handler)

    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):   # SIGBREAK = Ctrl+Break, Windows only
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            signal.signal(sig, _on_signal)
        except (ValueError, OSError):
            log.debug("Could not hook %s", name, exc_info=True)
    return "signal"


async def _open_when_up(server, link: str) -> None:
    """Open the signed-in dashboard once the server answers (when: dashboard_signin.should_open_at_start)."""
    import webbrowser

    for _ in range(100):
        if getattr(server, "started", False):
            break
        await asyncio.sleep(0.1)
    try:
        webbrowser.open(link)
    except Exception:
        log.debug("Could not open the browser", exc_info=True)


async def _run() -> None:
    """Load config, start Core and uvicorn in one event loop, wait for a stop. Returns True to restart."""
    ensure_seed_files()
    try:
        config = load_config()
    except ConfigError as exc:
        sys.stderr.write(f"ERROR: {exc}\n")
        raise SystemExit(1) from exc
    level = config.get("core", {}).get("log_level", "INFO").upper()
    logging.basicConfig(
        level=getattr(logging, level, logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    # the cleaned troubleshooting log in data/logs_to_share (core/debug_log.py, core.log_files);
    # it lowers the root logger to DEBUG for the file and keeps the console at ``level``
    from core import debug_log
    debug_log.start(config, ROOT)

    host = os.environ.get("STREAM_CORE_HOST") or config.get("core", {}).get("host", "127.0.0.1")
    port = int(os.environ.get("STREAM_CORE_PORT") or config.get("core", {}).get("port", 3850))
    signin_link = announce_dashboard(config, host, port)

    core = StreamCore(config)
    app = create_app(core.state)

    # Start Core background work
    await core.start()

    # Run uvicorn in the same event loop
    uvi_config = uvicorn.Config(
        app,
        host=host,
        port=port,
        log_level=level.lower(),
        loop="asyncio",
    )
    server = uvicorn.Server(uvi_config)
    debug_log.attach("uvicorn")   # (uvicorn's own lines don't reach the root logger)

    # Graceful shutdown on SIGINT/SIGTERM (and on Windows too: install_stop_signals)
    loop = asyncio.get_running_loop()
    stop_event = asyncio.Event()

    restart = {"wanted": False}

    def _request_restart():
        """Dashboard Restart button: stop cleanly, then come back (see core/restart.py)."""
        log.warning("Restart requested from the dashboard")
        restart["wanted"] = True
        # let the HTTP answer go out first
        loop.call_later(0.5, stop_event.set)

    core.state.request_restart = _request_restart

    install_stop_signals(loop, stop_event)

    serve_task = asyncio.create_task(server.serve())
    pending: set = {serve_task}   # what the finally cancels; _serve_until_stop keeps it current
    # Everything from here on runs inside try / finally: whatever ends the wait below (a stop
    # signal, the server ending, an error, or asyncio cancelling _run after a second Ctrl+C), the
    # shutdown in the finally block still runs, so core.stop() saves and refunds what it must.
    try:
        await _serve_until_stop(core, app, config, server, serve_task, stop_event, signin_link,
                                pending_out=pending)
    finally:
        server.should_exit = True
        try:
            await core.state.phone_server.stop()   # the phone door closes with Core
        except Exception:
            log.exception("phone remote stop failed")
        try:
            await core.stop()
        except Exception:
            log.exception("Stream Core stop failed")
        if restart["wanted"]:
            # free the port before the next Core binds it
            try:
                await asyncio.wait_for(serve_task, timeout=5)
            except (asyncio.TimeoutError, Exception):
                pass
        for t in pending:
            t.cancel()
        debug_log.stop()   # closed normally: no "didn't close normally" note next start
    return restart["wanted"]


async def _serve_until_stop(core, app, config, server, serve_task, stop_event, signin_link,
                            pending_out: set) -> None:
    """The running part of _run: open the phone door if it was on, open the dashboard when wanted,
    then wait until the web server ends or ``stop_event`` is set. Tasks still running at the end
    are added to ``pending_out`` for _run's finally to cancel. Only _run calls this.
    """

    # Phone remote (api/phone_server.py): the paired phones' own door on the home network, port
    # 3860, only while switched on. With "Turn off when Core closes" (stop_on_exit) it always
    # starts off; otherwise it opens again if it was on.
    from api.phone_server import PhoneServer
    from core.phone_remote import PhoneRemote
    phone_remote = PhoneRemote(ROOT, config)
    core.state.phone_remote = phone_remote
    core.state.phone_server = PhoneServer(core.state, phone_remote, app, ROOT)
    if phone_remote.settings["enabled"]:
        if phone_remote.settings["stop_on_exit"]:
            live = core.state.config or config
            live["phone_remote"] = {**(live.get("phone_remote") or {}), "enabled": False}
            phone_remote.configure(live)
            try:
                from core.config import save_config
                save_config(live)
            except Exception:
                log.exception("couldn't save phone_remote.enabled = false")
        else:
            await core.state.phone_server.start()
    stop_task = asyncio.create_task(stop_event.wait())
    # core.open_dashboard, or the dashboard has never signed in on this PC (first start after
    # the install wizard): open it signed in, so nobody has to find the token
    from core.dashboard_signin import should_open_at_start
    if signin_link and should_open_at_start(config, ROOT):
        asyncio.create_task(_open_when_up(server, signin_link))

    pending_out.add(stop_task)
    _done, pending = await asyncio.wait(
        [serve_task, stop_task],
        return_when=asyncio.FIRST_COMPLETED,
    )
    pending_out.clear()
    pending_out.update(pending)


def main():
    """Run Core; on a dashboard restart re-exec Python, or exit with RESTART_EXIT_CODE for the .bat to loop."""
    from core.restart import RESTART_EXIT_CODE, can_restart

    try:
        again = asyncio.run(_run())
    except KeyboardInterrupt:
        again = False
    if again:
        _ok, how = can_restart()
        if how == "exec":
            os.execv(sys.executable, [sys.executable] + sys.argv)
        sys.exit(RESTART_EXIT_CODE)


if __name__ == "__main__":
    main()
