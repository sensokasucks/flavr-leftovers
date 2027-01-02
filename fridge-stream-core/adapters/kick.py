"""
Kick.com adapter.

Listens to live chat via the public Pusher WebSocket (same approach as the
original Node bridge). Viewer counts are polled from the unofficial but
stable /api/v2/channels/{slug} endpoint.

Posting into Kick chat goes through the official Kick API instead, with the streamer's own
Kick app and sign-in (adapters/kick_auth.py, Settings → Kick → Connect Kick). Reading chat
never needs that sign-in.

Flow: find the channel's chatroom id (config ``kick.chatroom_id``, else a kick.com API
lookup that is then saved into config.yaml), ask Kick for the current Pusher key, subscribe
to the chatroom (and channel) Pusher channels, and turn their events into ChatEvents,
removals and alerts. Settings live in the ``kick:`` block of config.yaml.
"""

from __future__ import annotations

import asyncio
import json
from collections import deque
import logging
from typing import Any, Optional

import httpx
import websockets
from websockets.exceptions import ConnectionClosed

from adapters.base import BaseAdapter
from adapters.kick_auth import get_auth as get_kick_auth
from adapters.kick_avatars import KickAvatars


def kick_reply_to(data: dict) -> Optional[dict]:
    """Kick's reply button puts the original under ``metadata``:
    ``{"original_sender": {"id", "username"}, "original_message": {"id", "content"}}``.
    Returns ChatEvent.reply_to, or None when the message isn't a reply."""
    meta = data.get("metadata") if isinstance(data, dict) else None
    if isinstance(meta, str):
        try:
            meta = json.loads(meta)
        except (json.JSONDecodeError, TypeError):
            meta = None
    if not isinstance(meta, dict):
        return None
    sender = meta.get("original_sender") or {}
    original = meta.get("original_message") or {}
    who = str(sender.get("username") or sender.get("slug") or "").strip() if isinstance(sender, dict) else ""
    if not who:
        return None
    text = str(original.get("content") or "").strip() if isinstance(original, dict) else ""
    return {"user": who, "message": text[:200], "message_id": str(original.get("id") or "") if isinstance(original, dict) else ""}
from core.event_bus import EventBus
from core.metrics import MetricsAggregator
from core.models import ChatEvent, ChatUser, Platform
from core.platform_links import kick_slug

log = logging.getLogger("adapters.kick")

# Kick's public Pusher app. Kick changes the key now and then (32cbd69e… stopped working in
# October 2026 with close code 4001 "App key … not in this cluster"), so Core asks Kick for the
# current one at every connect (`fetch_pusher_credentials`) and only falls back to these.
PUSHER_KEY = "34bf7a0ff419a2a775b9"
PUSHER_CLUSTER = "us2"
# The kick.com web client gets its realtime key from here (no sign-in needed)
REALTIME_URL = "https://web.kick.com/api/v1/realtime/connection"


def pusher_url(key: str = PUSHER_KEY, cluster: str = PUSHER_CLUSTER) -> str:
    """WebSocket address of Kick's Pusher app, with the query string Pusher's JS client sends."""
    return (
        f"wss://ws-{cluster}.pusher.com/app/{key}"
        "?protocol=7&client=js&version=8.4.0&flash=false"
    )


PUSHER_URL = pusher_url()


def pusher_credentials_from(data: Any) -> Optional[tuple[str, str]]:
    """(app_key, cluster) from Kick's realtime answer, or None.

    Shape: ``{"data": {"connections": [{"provider": "pusher",
    "credentials": {"app_key": "...", "cluster": "us2"}}]}}``."""
    if not isinstance(data, dict):
        return None
    inner = data.get("data") if isinstance(data.get("data"), dict) else data
    conns = inner.get("connections") if isinstance(inner, dict) else None
    if not isinstance(conns, list):
        return None
    for conn in conns:
        if not isinstance(conn, dict):
            continue
        provider = str(conn.get("provider") or conn.get("type") or "pusher").lower()
        creds = conn.get("credentials")
        if provider != "pusher" or not isinstance(creds, dict):
            continue
        key = str(creds.get("app_key") or creds.get("key") or "").strip()
        cluster = str(creds.get("cluster") or PUSHER_CLUSTER).strip()
        if key and key.isalnum() and cluster.replace("-", "").isalnum():
            return key, cluster
    return None


def is_bad_key_close(exc: BaseException) -> bool:
    """Pusher closes with 4001 when the app key is wrong for the cluster (Kick changed it)."""
    for attr in ("rcvd", "sent"):
        frame = getattr(exc, attr, None)
        if frame is not None and getattr(frame, "code", None) == 4001:
            return True
    return getattr(exc, "code", None) == 4001

# Cloudflare blocks custom bot UAs on kick.com/api — look like a normal browser.
BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/122.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://kick.com/",
    "Origin": "https://kick.com",
}


# Pusher event names Core reacts to (Kick's Laravel class names, backslashes included).
# mod actions on the chatroom channel (names from Kick's web client; payloads logged once)
KICK_REMOVE_EVENTS = ("App\\Events\\MessageDeletedEvent", "App\\Events\\UserBannedEvent",
                      "App\\Events\\ChatroomClearEvent")
KICK_SUB_EVENTS = ("App\\Events\\SubscriptionEvent", "App\\Events\\GiftedSubscriptionsEvent")


def kick_sub_alert(event_name: str, data: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Pusher sub events on the chatroom channel → `_emit_alert` kwargs.

    Both the `.v2` and the old chatroom channel may deliver the same event, so the
    adapter drops repeats (`KickAdapter._seen_subs`).
    """
    if event_name.endswith("GiftedSubscriptionsEvent"):
        gifter = str(data.get("gifter_username") or "")
        names = data.get("gifted_usernames") or []
        qty = len(names) if isinstance(names, list) and names else 1
        if not gifter:
            return None
        return {"kind": "gift", "username": gifter, "display_name": gifter, "qty": qty}
    user = str(data.get("username") or "")
    if not user:
        return None
    try:
        months = int(data.get("months") or 1)
    except (TypeError, ValueError):
        months = 1
    if months > 1:
        return {"kind": "resub", "username": user, "display_name": user, "months": months}
    return {"kind": "subscribe", "username": user, "display_name": user}


# Raids (Kick calls them hosts) arrive on the chatroom channel; Kicks (Kick's own tips) on the
# channel's own Pusher channel. Names seen from Kick's web client; payload fields are read
# defensively because Kick doesn't document them (the first one of each is logged in full).
KICK_HOST_EVENTS = ("StreamHostEvent",)
KICK_TIP_EVENTS = ("KicksGifted",)


def _event_short(event_name: str) -> str:
    """``App\\Events\\StreamHostEvent`` -> ``StreamHostEvent``."""
    return event_name.rsplit("\\", 1)[-1]


def kick_removed(event_name: str, data: dict) -> dict:
    """Kick mod action → ``_emit_removed`` kwargs ({} when there is nothing to take away)."""
    if event_name.endswith("ChatroomClearEvent"):
        return {"everything": True}
    if event_name.endswith("MessageDeletedEvent"):
        m = data.get("message") if isinstance(data.get("message"), dict) else {}
        return {"message_id": str(m.get("id") or "")} if m.get("id") else {}
    if event_name.endswith("UserBannedEvent"):
        u = data.get("user") if isinstance(data.get("user"), dict) else {}
        return {"user_id": str(u.get("id") or ""), "username": str(u.get("username") or u.get("slug") or "")}
    return {}


def kick_event_alert(event_name: str, data: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Pusher host / Kicks events → `_emit_alert` kwargs (None when the payload has no name)."""
    short = _event_short(event_name)
    if short in KICK_HOST_EVENTS:
        host = str(data.get("host_username") or data.get("username") or "")
        if not host:
            return None
        try:
            viewers = int(data.get("number_viewers") or data.get("viewers") or 0)
        except (TypeError, ValueError):
            viewers = 0
        msg = str(data.get("optional_message") or data.get("message") or "")
        if viewers > 0:
            return {"kind": "raid", "username": host, "display_name": host, "viewers": viewers, "message": msg}
        return {"kind": "host", "username": host, "display_name": host, "message": msg}
    if short in KICK_TIP_EVENTS:
        sender = data.get("sender") or data.get("user") or {}
        if not isinstance(sender, dict):
            sender = {}
        name = str(sender.get("username") or sender.get("slug") or data.get("username")
                   or data.get("gifter_username") or "")
        if not name:
            return None
        gift = data.get("gift") if isinstance(data.get("gift"), dict) else {}
        amount: Any = gift.get("amount") or data.get("amount") or data.get("kicks") or 0
        try:
            amount = float(amount)
        except (TypeError, ValueError):
            amount = 0.0
        if amount <= 0:
            return None
        msg = data.get("message")       # (the viewer's message sits beside the gift, not inside it)
        if isinstance(msg, dict):
            msg = msg.get("content") or msg.get("message") or ""
        # the gift's own name / picture when Kick sends them (not seen in a capture yet)
        item = str(gift.get("name") or gift.get("title") or "")
        image = next((str(gift[k]) for k in ("image_url", "image", "icon_url", "icon")
                      if isinstance(gift.get(k), str) and str(gift[k]).startswith("http")), "")
        return {"kind": "kicks", "username": name, "display_name": name,
                "user_id": str(sender.get("id") or ""), "amount": amount, "currency": "KICKs",
                "message": str(msg or ""), "item": item, "image": image}
    return None


# Chatroom lookup failed (Kick down, Cloudflare 403, network): try again after this many
# seconds, doubling up to LOOKUP_RETRY_MAX
LOOKUP_RETRY_FIRST = 15.0
LOOKUP_RETRY_MAX = 120.0


def _slug_key(name: str) -> str:
    """A Kick account name or channel slug in one comparable form: "Sensoka_FlaVR",
    "sensoka-flavr" and "kick.com/sensoka-flavr" all become "sensoka-flavr" (Kick's slugs are
    the lower-case name with "_" turned into "-"). Used by ``KickAdapter.can_send``."""
    return kick_slug(name or "").lower().replace("_", "-")


def _opt_int(raw: Any, name: str) -> Optional[int]:
    """A numeric id from config, or None. A typo is logged instead of stopping Core."""
    if raw in (None, "", 0, "0"):
        return None
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        log.warning("%s should be a number, got %r: ignoring it", name, raw)
        return None


class KickAdapter(BaseAdapter):
    """Kick chat (Pusher WebSocket) plus a viewer-count poll every ``kick.poll_viewer_interval_sec``.

    ``send_message`` posts Core's replies into the channel through Kick's official API once the
    streamer has pressed Connect Kick (adapters/kick_auth.py); main.py ``_post_reply`` calls it
    and falls back to the overlay when ``can_send`` says no or the post fails.
    """

    platform = Platform.KICK

    def __init__(self, config: dict, bus: EventBus, metrics: MetricsAggregator):
        super().__init__(config, bus, metrics)
        kick_cfg = config.get("kick", {})
        self.slug: str = kick_slug(kick_cfg.get("channel_slug") or "")
        # Optional manual override if Kick's REST API keeps returning 403
        self.chatroom_id: Optional[int] = _opt_int(kick_cfg.get("chatroom_id"), "kick.chatroom_id")
        # The channel's own id (not the chatroom's): Kicks arrive on its Pusher channel. Found by
        # the viewer poll, or set kick.channel_id by hand.
        self.channel_id: Optional[int] = _opt_int(kick_cfg.get("channel_id"), "kick.channel_id")
        self._lookup_error = ""
        self._ws = None
        self._channel_subscribed = False
        # Pusher app key + cluster: kick.pusher_key / kick.pusher_cluster pin them by hand,
        # otherwise asked from Kick before each connect (see fetch_pusher_credentials)
        self._pusher_key_pinned = bool(str(kick_cfg.get("pusher_key") or "").strip())
        self.pusher_key: str = str(kick_cfg.get("pusher_key") or PUSHER_KEY).strip()
        self.pusher_cluster: str = str(kick_cfg.get("pusher_cluster") or PUSHER_CLUSTER).strip()
        self._logged_events: set[str] = set()
        self.poll_interval: float = float(kick_cfg.get("poll_viewer_interval_sec", 15))
        self._ws_task: Optional[asyncio.Task] = None
        self._viewer_task: Optional[asyncio.Task] = None
        self._stop_event = asyncio.Event()
        # Chatter profile pictures (looked up once per chatter, cached in data/)
        self.avatars = KickAvatars(bool(kick_cfg.get("avatars", True)))
        # Recent sub events; both chatroom channels can deliver the same one
        self._seen_subs: deque[str] = deque(maxlen=64)
        # Recent chat message ids (Stream Core audit #3, BUGS_NOTICED 2026-10-19): Core listens to both chatroom
        # channels (the new .v2 and the old one), so a line Kick sends on both would otherwise be shown,
        # rewarded and RUN twice (a "!predict 1 50" betting 100). Checked in _on_chat_message; lines without an
        # id always pass. 500 ids is far more than the few seconds the two copies can be apart in a busy chat.
        self._seen_chat: deque[str] = deque(maxlen=500)
        self._seen_chat_set: set[str] = set()

    async def start(self) -> None:
        """Find the chatroom and start the chat + viewer tasks. Returns quickly; retries run in the background."""
        if not self.slug or self.slug.startswith("YOUR_"):
            log.warning("Kick channel_slug not configured – adapter disabled")
            self._set_stopped("No Kick channel set. Type your channel name under Settings → Core + chat platforms.")
            return

        if not self.chatroom_id:
            self.chatroom_id = await self._resolve_chatroom_id(self.slug)
            if self.chatroom_id:
                # Persist so the next start skips the lookup (and survives 403s)
                self._persist_chatroom_id(self.chatroom_id)
        else:
            log.info("Using configured chatroom_id=%s (skipping API lookup)", self.chatroom_id)

        self._running = True
        self._stop_event.clear()
        if self.chatroom_id:
            self._ws_task = asyncio.create_task(self._ws_loop(), name="kick-ws")
            log.info("Kick adapter started for channel '%s' (chatroom %s)", self.slug, self.chatroom_id)
        else:
            # Kick down, Cloudflare 403 or no network at start: keep trying in the background
            log.error(
                "Could not resolve Kick chatroom id for '%s' (%s). Retrying in the background. "
                "If it keeps failing, set kick.chatroom_id by hand: "
                "open https://kick.com/api/v2/channels/%s in a browser and copy chatroom.id.",
                self.slug,
                self._lookup_error or "lookup failed",
                self.slug,
            )
            self._set_retrying(self._lookup_message())
            self._ws_task = asyncio.create_task(self._lookup_then_connect(), name="kick-lookup")
        self._viewer_task = asyncio.create_task(self._viewer_loop(), name="kick-viewers")

    def _lookup_message(self) -> str:
        """Dashboard text while the chatroom id is still unknown."""
        why = self._lookup_error or "the lookup failed"
        return (
            f"Can't find the Kick chat room for '{self.slug}' ({why}). "
            "Retrying by itself; or set the chatroom id under Settings → Advanced."
        )

    async def _lookup_then_connect(self) -> None:
        """Retry the chatroom lookup (15 s doubling to 120 s), then run the chat loop."""
        delay = LOOKUP_RETRY_FIRST
        while self._running and not self.chatroom_id:
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=delay)
                return
            except asyncio.TimeoutError:
                pass
            delay = min(delay * 2, LOOKUP_RETRY_MAX)
            if self.chatroom_id:  # the viewer poll found it meanwhile
                break
            cid = await self._resolve_chatroom_id(self.slug)
            if cid:
                self.chatroom_id = cid
                self._persist_chatroom_id(cid)
                log.info("Kick chatroom found on retry: %s", cid)
                break
            self._set_retrying(self._lookup_message())
        if self._running and self.chatroom_id:
            await self._ws_loop()

    async def stop(self) -> None:
        """Cancel the chat and viewer tasks and save the picture cache."""
        self._running = False
        self._set_stopped()
        self._stop_event.set()
        for task in (self._ws_task, self._viewer_task):
            if task and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        self.avatars.stop()
        log.info("Kick adapter stopped")

    def can_send(self) -> tuple[bool, str]:
        """(can Core post into this Kick chat now, why not). Asked by main.py ``_post_reply``.

        Needs Connect Kick with the ``chat:write`` scope, signed in as the account whose channel
        this adapter reads (``kick.channel_slug``): Kick posts into the signed-in account's own
        channel, so with another account the reply would land in the wrong chat.
        """
        auth = get_kick_auth(self.config)
        if not auth.connected:
            return False, "Kick is not connected (Settings → Kick → Connect Kick)"
        if "chat:write" not in (auth.status().get("scopes") or []):
            return False, "the Kick sign-in can't post in chat; press Reconnect on the Kick card"
        who = _slug_key(auth.login)
        if who and self.slug and who != _slug_key(self.slug):
            return False, (f"Kick is connected as {auth.login}, but Core reads kick.com/{self.slug}; "
                           "connect with the channel's own account")
        return True, ""

    async def send_message(self, text: str, reply_to_message_id: str = "",
                           reply_to_user: str = "") -> bool:
        """Post ``text`` into the streamer's Kick chat through Kick's official API.

        Called by main.py ``_post_reply`` (command answers, game and chat game lines) after
        ``can_send``. With ``reply_to_message_id`` (the Kick message id of the line being
        answered) Kick shows it as a reply to that line, so ``reply_to_user`` isn't needed.
        Uses the shared KickAuth (``kick.client_id`` / ``client_secret`` + Connect Kick).
        """
        auth = get_kick_auth(self.config)
        # noted before posting: Pusher can deliver the echo before Kick's HTTP answer arrives
        self._remember_sent(text)
        ok, why = await auth.send_chat(text, reply_to_message_id=reply_to_message_id or "")
        if not ok:
            self._forget_sent(text)
            self.last_send_error = why
            log.info("Kick reply not posted, showing it on the overlay instead: %s", why)
        else:
            self.last_send_error = ""
        return ok

    # ------------------------------------------------------------------
    # Discovery
    # ------------------------------------------------------------------

    @staticmethod
    def _extract_chatroom_id(data: Any) -> Optional[int]:
        """Pull chatroom id from any of the shapes Kick has returned over time."""
        if not isinstance(data, dict):
            return None

        def _from_obj(obj: Any) -> Optional[int]:
            if not isinstance(obj, dict):
                return None
            chatroom = obj.get("chatroom")
            if isinstance(chatroom, dict) and chatroom.get("id") is not None:
                return int(chatroom["id"])
            if chatroom is not None and not isinstance(chatroom, dict):
                try:
                    return int(chatroom)
                except (TypeError, ValueError):
                    pass
            for key in ("chatroom_id", "chatroomId", "id"):
                # Only treat top-level "id" as chatroom when nested under chatroom-ish keys
                if key == "id":
                    continue
                val = obj.get(key)
                if val is not None:
                    try:
                        return int(val)
                    except (TypeError, ValueError):
                        pass
            return None

        cid = _from_obj(data)
        if cid is not None:
            return cid
        nested = data.get("data")
        if isinstance(nested, dict):
            cid = _from_obj(nested)
            if cid is not None:
                return cid
        return None

    async def _resolve_chatroom_id(self, slug: str) -> Optional[int]:
        """
        Try several public endpoints and header variants.

        Kick/Cloudflare often 403s automated clients. When a lookup succeeds we
        persist the id to config.yaml so later starts do not need the API again.
        """
        encoded = slug  # slug is already path-safe for Kick
        urls = [
            f"https://kick.com/api/v2/channels/{encoded}",
            f"https://kick.com/api/v1/channels/{encoded}",
            f"https://kick.com/api/v1/channels/{encoded}/chat",
            f"https://kick.com/api/v2/channels/{encoded}/chatroom",
        ]
        header_variants = [
            BROWSER_HEADERS,
            {
                **BROWSER_HEADERS,
                "Accept": "application/json",
                "Sec-Fetch-Dest": "empty",
                "Sec-Fetch-Mode": "cors",
                "Sec-Fetch-Site": "same-origin",
            },
            {
                "User-Agent": BROWSER_HEADERS["User-Agent"],
                "Accept": "application/json",
            },
        ]

        saw_403 = False
        self._lookup_error = ""
        errors: list[str] = []
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
            for headers in header_variants:
                for url in urls:
                    try:
                        r = await client.get(url, headers=headers)
                        if r.status_code == 403:
                            saw_403 = True
                            log.debug("Kick 403 for %s", url)
                            continue
                        if r.status_code == 404:
                            log.error("Kick channel '%s' not found (404)", slug)
                            self._lookup_error = "Kick says there is no channel with that name"
                            return None
                        if r.status_code != 200:
                            log.debug("Kick %s → HTTP %s", url, r.status_code)
                            errors.append(f"Kick answered {r.status_code}")
                            continue
                        try:
                            data = r.json()
                        except Exception:
                            continue
                        cid = self._extract_chatroom_id(data)
                        if cid:
                            log.info("Resolved Kick chatroom id: %s via %s", cid, url)
                            return cid
                    except Exception as e:
                        log.debug("Lookup failed for %s: %s", url, e)
                        errors.append("can't reach kick.com")

        if saw_403:
            self._lookup_error = "Kick blocked the lookup (403)"
        elif errors:
            self._lookup_error = errors[-1]
        if saw_403:
            log.warning(
                "Kick/Cloudflare blocked chatroom lookup for '%s' (403). "
                "Open https://kick.com/api/v2/channels/%s in a browser, "
                "copy chatroom.id into config.yaml, or run wizard.py.",
                slug,
                slug,
            )
        return None

    def _persist_chatroom_id(self, chatroom_id: int) -> None:
        """Write resolved id back into config.yaml so future starts skip the API."""
        try:
            from core.config import load_config, save_config

            cfg = load_config()
            kick = dict(cfg.get("kick") or {})
            existing = kick.get("chatroom_id")
            if existing not in (None, "", 0, "0") and int(existing) == int(chatroom_id):
                return
            kick["chatroom_id"] = int(chatroom_id)
            cfg["kick"] = kick
            path = save_config(cfg)
            log.info("Saved kick.chatroom_id=%s to %s", chatroom_id, path)
            # Keep in-memory config in sync if Core holds a reference
            self.config["kick"] = kick
        except Exception:
            log.exception("Could not persist kick.chatroom_id=%s", chatroom_id)

    # ------------------------------------------------------------------
    # Viewer polling
    # ------------------------------------------------------------------

    async def _viewer_loop(self) -> None:
        """Poll viewers every ``poll_interval`` seconds until stopped."""
        while self._running:
            try:
                await self._poll_viewers()
            except Exception:
                log.exception("viewer poll error")
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.poll_interval)
                break
            except asyncio.TimeoutError:
                pass

    async def _poll_viewers(self) -> None:
        """Read the channel API: viewer count, and as a side job the chatroom / channel ids if still missing."""
        url = f"https://kick.com/api/v2/channels/{self.slug}"
        try:
            async with httpx.AsyncClient(timeout=10.0, headers=BROWSER_HEADERS) as client:
                r = await client.get(url)
                if r.status_code != 200:
                    return
                data = r.json()
                if not self.chatroom_id:
                    cid = self._extract_chatroom_id(data)
                    if cid:
                        self.chatroom_id = cid
                        self._persist_chatroom_id(cid)
                        log.info("Kick chatroom id %s found by the viewer poll", cid)
                if not self.channel_id and data.get("id"):
                    try:
                        self.channel_id = int(data["id"])
                        log.info("Kick channel id %s (for Kicks)", self.channel_id)
                    except (TypeError, ValueError):
                        pass
                if self.channel_id and not self._channel_subscribed and self._ws is not None:
                    try:
                        await self._subscribe_channel(self._ws)
                    except Exception:
                        log.debug("Kick channel subscribe failed", exc_info=True)
                livestream = data.get("livestream") or {}
                # Core's stream start / end (core/stream_state.py); repeats are ignored there
                self.bus.report_live("kick", bool(livestream.get("is_live")), "viewer poll")
                if livestream.get("is_live"):
                    count = livestream.get("viewer_count") or livestream.get("viewers") or 0
                else:
                    count = 0
                self.metrics.set_viewers(Platform.KICK, int(count))
        except Exception as e:
            log.debug("viewer poll failed: %s", e)

    # ------------------------------------------------------------------
    # Pusher WebSocket
    # ------------------------------------------------------------------

    async def fetch_pusher_credentials(self) -> Optional[tuple[str, str]]:
        """Ask Kick for its current Pusher app key and cluster (what kick.com itself does)."""
        import uuid

        body = {
            "client": {"id": str(uuid.uuid4()), "type": "web"},
            "capabilities": {"accepted_providers": [{"provider": "pusher"}]},
        }
        headers = {**BROWSER_HEADERS, "Content-Type": "application/json"}
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                r = await client.post(REALTIME_URL, json=body, headers=headers)
            if r.status_code != 200:
                log.debug("Kick realtime lookup → HTTP %s", r.status_code)
                return None
            return pusher_credentials_from(r.json())
        except Exception as e:
            log.debug("Kick realtime lookup failed: %s", e)
            return None

    async def _refresh_pusher_key(self) -> None:
        """Before each connect, take Kick's current key unless kick.pusher_key pins one."""
        if self._pusher_key_pinned:
            return
        found = await self.fetch_pusher_credentials()
        if found and found != (self.pusher_key, self.pusher_cluster):
            self.pusher_key, self.pusher_cluster = found
            log.info("Kick chat key from Kick: %s (cluster %s)", self.pusher_key, self.pusher_cluster)

    async def _ws_loop(self) -> None:
        """Keep the Pusher connection up; reconnect after 3 s growing to 30 s."""
        backoff = 3.0
        while self._running:
            await self._refresh_pusher_key()
            try:
                async with websockets.connect(
                    pusher_url(self.pusher_key, self.pusher_cluster),
                    ping_interval=20,
                    ping_timeout=20,
                    max_size=2**22,
                ) as ws:
                    log.info("Kick Pusher connected")
                    self._set_connected()
                    backoff = 3.0
                    self._ws = ws
                    self._channel_subscribed = False
                    await self._subscribe(ws)
                    async for raw in ws:
                        if not self._running:
                            break
                        await self._handle_raw(raw)
            except ConnectionClosed as e:
                if is_bad_key_close(e):
                    hint = (" kick.pusher_key in config.yaml is out of date; clear it"
                            if self._pusher_key_pinned else " asking Kick for the new one")
                    log.warning("Kick refused chat key %s (cluster %s):%s – reconnecting in %.1fs",
                                self.pusher_key, self.pusher_cluster, hint, backoff)
                    self._set_retrying("Kick refused Core's chat key; asking Kick for the new one.")
                else:
                    log.warning("Kick WS closed: %s – reconnecting in %.1fs", e, backoff)
                    self._set_retrying(f"Kick chat disconnected; reconnecting in {backoff:.0f} s.")
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.error("Kick WS error: %s – reconnecting in %.1fs", e, backoff)
                self._set_retrying(f"Kick chat error ({e}); reconnecting in {backoff:.0f} s.")

            if not self._running:
                break
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=backoff)
                break
            except asyncio.TimeoutError:
                pass
            backoff = min(backoff * 1.5, 30.0)

    async def _subscribe(self, ws) -> None:
        """Join the chatroom's Pusher channels (public, so ``auth`` is empty)."""
        # Primary chatroom channel
        await ws.send(json.dumps({
            "event": "pusher:subscribe",
            "data": {"auth": "", "channel": f"chatrooms.{self.chatroom_id}.v2"},
        }))
        # Older variant still receives some events
        await ws.send(json.dumps({
            "event": "pusher:subscribe",
            "data": {"auth": "", "channel": f"chatrooms.{self.chatroom_id}"},
        }))
        if self.channel_id:
            await self._subscribe_channel(ws)

    async def _subscribe_channel(self, ws) -> None:
        """The channel's own Pusher channels (Kicks and other channel-wide events)."""
        for name in (f"channel_{self.channel_id}", f"channel.{self.channel_id}"):
            await ws.send(json.dumps({"event": "pusher:subscribe", "data": {"auth": "", "channel": name}}))
        self._channel_subscribed = True

    async def _handle_raw(self, raw: str | bytes) -> None:
        """Route one Pusher frame. Pusher sends ``data`` as a JSON string inside the JSON frame."""
        try:
            msg = json.loads(raw if isinstance(raw, str) else raw.decode("utf-8", "ignore"))
        except json.JSONDecodeError:
            return

        event_name = msg.get("event", "")
        if event_name == "pusher:ping":
            # websockets library handles protocol pings; this is app-level
            return

        if event_name in (
            "App\\Events\\ChatMessageEvent",
            "App\\Events\\ChatMessageSentEvent",
        ):
            data = msg.get("data")
            if isinstance(data, str):
                try:
                    data = json.loads(data)
                except json.JSONDecodeError:
                    return
            if isinstance(data, dict):
                await self._on_chat_message(data)
            return

        if event_name in KICK_REMOVE_EVENTS:
            data = msg.get("data")
            if isinstance(data, str):
                try:
                    data = json.loads(data)
                except json.JSONDecodeError:
                    return
            if isinstance(data, dict):
                await self._emit_removed(**kick_removed(event_name, data))
            return

        if _event_short(event_name) in KICK_HOST_EVENTS + KICK_TIP_EVENTS:
            data = msg.get("data")
            if isinstance(data, str):
                try:
                    data = json.loads(data)
                except json.JSONDecodeError:
                    return
            if not isinstance(data, dict):
                return
            short = _event_short(event_name)
            if short not in self._logged_events:
                # Kick doesn't document these payloads: keep the first of each in the log
                self._logged_events.add(short)
                log.info("[Kick] first %s payload: %s", short, json.dumps(data, default=str)[:800])
            key = short + json.dumps(data, sort_keys=True, default=str)
            if key in self._seen_subs:
                return
            self._seen_subs.append(key)
            alert = kick_event_alert(event_name, data)
            if alert:
                await self._emit_alert(**alert)
            return

        if event_name in KICK_SUB_EVENTS:
            data = msg.get("data")
            if isinstance(data, str):
                try:
                    data = json.loads(data)
                except json.JSONDecodeError:
                    return
            if not isinstance(data, dict):
                return
            key = event_name + json.dumps(data, sort_keys=True, default=str)
            if key in self._seen_subs:
                return
            self._seen_subs.append(key)
            alert = kick_sub_alert(event_name, data)
            if alert:
                await self._emit_alert(**alert)

    def _repeat_line(self, mid: str) -> bool:
        """True when chat message ``mid`` was already handled (the same line on the second chatroom channel).
        Remembers the last 500 ids (``_seen_chat``, a set beside it for the quick look-up). "" = no id = never
        a repeat. Called by _on_chat_message before anything is emitted."""
        if not mid:
            return False
        if mid in self._seen_chat_set:
            return True
        if len(self._seen_chat) == self._seen_chat.maxlen:
            self._seen_chat_set.discard(self._seen_chat[0])
        self._seen_chat.append(mid)
        self._seen_chat_set.add(mid)
        return False

    async def _on_chat_message(self, data: dict[str, Any]) -> None:
        """Kick chat message payload -> ChatEvent on the bus (picture looked up if Kick left it out)."""
        sender = data.get("sender") or {}
        username = (
            sender.get("username")
            or sender.get("slug")
            or sender.get("identity", {}).get("username")
            or "unknown"
        )
        content = (data.get("content") or data.get("message") or "").strip()
        if not content:
            return
        if self._repeat_line(str(data.get("id") or data.get("message_id") or "")):
            return

        # Identity / badges (Kick sends a fair amount of info)
        identity = sender.get("identity") or {}
        badges = []
        for b in identity.get("badges") or sender.get("badges") or []:
            if isinstance(b, dict):
                badges.append(b.get("type") or b.get("name") or str(b))
            else:
                badges.append(str(b))

        is_mod = any(b.lower() in ("moderator", "mod", "broadcaster") for b in badges)
        is_sub = any("subscriber" in b.lower() or "sub" == b.lower() for b in badges)
        is_vip = any("vip" in b.lower() for b in badges)

        user = ChatUser(
            platform=Platform.KICK,
            id=str(sender.get("id") or username),
            username=username,
            display_name=sender.get("username") or username,
            is_mod=is_mod,
            is_vip=is_vip,
            is_subscriber=is_sub,
            badges=badges,
            color=identity.get("color"),
        )
        slug = str(sender.get("slug") or username)
        pic = sender.get("profile_pic") or self.avatars.get(slug)
        if pic:
            user.profile_image_url = str(pic)
        if not sender.get("profile_pic"):
            uid, uname = user.id, user.username

            async def _found(url: str) -> None:
                await self.bus.publish_user_update(
                    {"platform": "kick", "id": uid, "username": uname, "profile_image_url": url}
                )

            # new chatter, or a saved link old enough to re-check (does nothing while it's fresh)
            self.avatars.request(slug, _found)

        event = ChatEvent(
            platform=Platform.KICK,
            user=user,
            message=content,
            message_id=str(data.get("id") or data.get("message_id") or ""),
            raw=data,
            reply_to=kick_reply_to(data),
        )

        log.debug("[Kick] %s: %s", user.username, content)
        await self._emit(event)
