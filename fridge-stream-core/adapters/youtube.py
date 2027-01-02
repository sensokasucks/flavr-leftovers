"""
YouTube Live Chat adapter (reads chat; posts Core's replies when signed in).

Two modes (config youtube.mode):

  official  – YouTube Data API v3 liveChatMessages.list
              Needs api_key + video_id (or live_chat_id). Uses daily quota.

  innertube – Unofficial InnerTube endpoint the website itself uses.
              Needs only video_id. No API key / quota. Payload shape can change.

Default mode is innertube when no api_key is set; official when api_key is present
unless mode is forced.

Settings live in the ``youtube:`` block of config.yaml. Both modes poll (there is no push),
turn each item into a ChatEvent / removal / alert through BaseAdapter, and fall back to
retrying until the stream is live. Helpers: youtube_avatar.py (photo size), youtube_capture.py
(notes InnerTube fields Core doesn't know yet).

Posting replies (``send_message``, called by main.py ``_post_reply``) needs Connect YouTube
(adapters/youtube_auth.py, the streamer's own Google client); reading never does.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import urllib.parse
from collections import OrderedDict, deque
from typing import Any, Optional

import httpx

from adapters.base import BaseAdapter
from adapters.youtube_auth import get_auth as get_youtube_auth
from adapters.youtube_avatar import best_photo
from adapters.youtube_capture import FieldScout
from core.event_bus import EventBus
from core.metrics import MetricsAggregator
from core.models import ChatEvent, ChatUser, Platform
from core.paid import parse_money
from core.platform_links import youtube_video_id

log = logging.getLogger("adapters.youtube")

VIDEOS_URL = "https://www.googleapis.com/youtube/v3/videos"
CHAT_URL = "https://www.googleapis.com/youtube/v3/liveChat/messages"
INNERTUBE_CHAT_URL = "https://www.youtube.com/youtubei/v1/live_chat/get_live_chat"

# Not live yet / chat gone: look again after RETRY_FIRST s, doubling up to RETRY_MAX s
RETRY_FIRST = 15.0
RETRY_MAX = 60.0
# this many failed polls in a row: start over (find the chat again)
MAX_POLL_FAILURES = 5
# youtube.poll_interval_sec: the fastest and slowest a user can set (0 = YouTube's suggestion)
MIN_POLL_SEC = 1.0
MAX_POLL_SEC = 30.0
# what Core waits when it follows YouTube's suggestion
AUTO_MIN_SEC = 2.0

# InnerTube is the website's own API, so Core asks like a normal desktop browser
BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/122.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}


def poll_interval_setting(value: Any) -> float:
    """youtube.poll_interval_sec → seconds (0 = follow YouTube's suggestion)."""
    try:
        sec = float(value or 0)
    except (TypeError, ValueError):
        return 0.0
    if sec != sec or sec <= 0:
        return 0.0
    return max(MIN_POLL_SEC, min(MAX_POLL_SEC, sec))


def next_poll_delay(suggested: float, setting: float, official: bool = False) -> float:
    """Seconds until the next chat check.

    ``suggested`` is YouTube's hint (timeoutMs / pollingIntervalMillis). With no setting Core
    follows it. A setting replaces it in innertube mode; the official API asks clients never to
    poll faster than its hint (and each check spends quota), so there a setting can only slow down.
    """
    try:
        suggested = float(suggested)
    except (TypeError, ValueError):
        suggested = 0.0
    auto = max(AUTO_MIN_SEC, suggested) if suggested == suggested else AUTO_MIN_SEC
    if not setting:
        return auto
    if official:
        return max(auto, setting)
    return setting


_NUM_RE = re.compile(r"\d[\d,.]*")


def _first_int(text: str) -> Optional[int]:
    """First number in a text, thousands separators removed ("Gifted 1,000" -> 1000)."""
    m = _NUM_RE.search(text or "")
    if not m:
        return None
    try:
        return int(re.sub(r"\D", "", m.group(0)))
    except ValueError:
        return None


def _member_months(header: str) -> int:
    """'Member for 6 months' / 'Member for 1 year' → months (at least 1)."""
    n = _first_int(header) or 1
    return n * 12 if "year" in (header or "").lower() else n


def _member_level(subtext: str) -> str:
    """'Welcome to Gold Tier!' → 'Gold Tier' (the membership level). Anything else → ''."""
    t = (subtext or "").strip().rstrip("!").strip()
    return t[len("welcome to "):].strip() if t.lower().startswith("welcome to ") else ""


# ----------------------------------------------------------------------
# Replies to Super Chats (InnerTube)
# ----------------------------------------------------------------------
# A Super Chat carries a Reply button; a reply carries a chip in front of the message
# (beforeContentButtons) titled with the name it answers. Both open the same reply thread,
# whose id ("Ug…") sits inside the button's base64 panel params, so a reply can be matched
# to the exact Super Chat it answers.

REPLY_PANEL_TAG = "PAreply_thread"
_THREAD_RE = re.compile(rb"Ug[A-Za-z0-9_-]{20,}")
# beforeContentButtons chips that are understood: MESSAGE = reply, CROWN_FILLED = leaderboard rank
KNOWN_CHIPS = {"MESSAGE", "CROWN_FILLED"}


def _panel(vm: dict) -> dict:
    """The engagement panel a buttonViewModel opens when tapped ({} if none)."""
    return (((vm.get("onTap") or {}).get("innertubeCommand") or {}).get("showEngagementPanelEndpoint") or {})


def reply_thread_id(vm: dict) -> str:
    """The reply thread a buttonViewModel opens, or "" when it opens something else."""
    panel = _panel(vm)
    if (panel.get("identifier") or {}).get("tag") != REPLY_PANEL_TAG:
        return ""
    params = urllib.parse.unquote(str((panel.get("globalConfiguration") or {}).get("params") or ""))
    if not params:
        return ""
    try:
        raw = base64.urlsafe_b64decode(params + "=" * (-len(params) % 4))
    except (ValueError, TypeError):
        return ""
    m = _THREAD_RE.search(raw)
    return m.group(0).decode("ascii") if m else ""


def superchat_thread_id(renderer: dict) -> str:
    """A Super Chat's own reply thread (from its Reply button)."""
    vm = ((((renderer.get("replyButton") or {}).get("pdgReplyButtonViewModel") or {})
           .get("replyButton") or {}).get("buttonViewModel") or {})
    return reply_thread_id(vm)


def reply_chip(renderer: dict) -> Optional[dict]:
    """{"user": "@Name", "thread": "Ug…"} when the message is a reply to a Super Chat."""
    for b in renderer.get("beforeContentButtons") or []:
        vm = (b or {}).get("buttonViewModel") or {}
        thread = reply_thread_id(vm)
        if thread or vm.get("iconName") == "MESSAGE":
            who = str(vm.get("title") or "").strip()
            if who:
                return {"user": who, "thread": thread}
    return None


def official_member_alert(snippet: dict, author: dict) -> tuple[bool, Optional[dict]]:
    """Data API membership events → (is a membership event, `_emit_alert` kwargs or None).

    Gift *recipients* (`giftMembershipReceivedEvent`) are membership events with no
    alert: the gifter's `membershipGiftingEvent` already covers them.
    """
    kind = snippet.get("type") or ""
    name = author.get("displayName") or ""
    # Same name as the chatter's ChatUser.username so Credits can tag them.
    who = {"username": name, "display_name": name, "user_id": str(author.get("channelId") or "")}
    if kind == "newSponsorEvent":
        d = snippet.get("newSponsorDetails") or {}
        return True, {"kind": "member", **who, "item": str(d.get("memberLevelName") or "")}
    if kind == "memberMilestoneChatEvent":
        d = snippet.get("memberMilestoneChatDetails") or {}
        return True, {"kind": "member_milestone", **who, "months": max(1, int(d.get("memberMonth") or 1)),
                      "message": d.get("userComment") or "", "item": str(d.get("memberLevelName") or "")}
    if kind == "membershipGiftingEvent":
        d = snippet.get("membershipGiftingDetails") or {}
        return True, {"kind": "member_gift", **who, "qty": max(1, int(d.get("giftMembershipsCount") or 1)),
                      "item": str(d.get("giftMembershipsLevelName") or "")}
    if kind == "giftMembershipReceivedEvent":
        return True, None
    return False, None


def youtube_removed(action: dict) -> dict:
    """A mod deleted a message (or everything someone said) → ``_emit_removed`` kwargs."""
    for key in ("markChatItemAsDeletedAction", "removeChatItemAction"):
        target = (action.get(key) or {}).get("targetItemId")
        if target:
            return {"message_id": str(target)}
    for key in ("markChatItemsByAuthorAsDeletedAction", "removeChatItemByAuthorAction"):
        channel = (action.get(key) or {}).get("externalChannelId")
        if channel:
            return {"user_id": str(channel)}
    return {}


class _QuotaSpent(RuntimeError):
    """The official Data API's daily quota is used up (a 403 whose reason is quotaExceeded / dailyLimitExceeded)."""


def quota_spent(response: "httpx.Response") -> bool:
    """Does this Data API answer say the daily quota is gone? (YouTube sends 403 with error.errors[].reason
    "quotaExceeded"; older keys "dailyLimitExceeded".) Read by YouTubeAdapter._loop_official."""
    if response.status_code != 403:
        return False
    try:
        errors = ((response.json() or {}).get("error") or {}).get("errors") or []
    except ValueError:
        return False
    return any(isinstance(e, dict) and e.get("reason") in ("quotaExceeded", "dailyLimitExceeded") for e in errors)


class YouTubeAdapter(BaseAdapter):
    """Polls one live video's chat, by the official Data API or InnerTube (see the module notes)."""

    platform = Platform.YOUTUBE

    def __init__(self, config: dict, bus: EventBus, metrics: MetricsAggregator):
        super().__init__(config, bus, metrics)
        cfg = config.get("youtube", {}) or {}
        self.api_key = (cfg.get("api_key") or "").strip()
        raw_video = (cfg.get("video_id") or "").strip()
        # a pasted link works too (watch?v=, youtu.be, /live/, Studio)
        self.video_id = youtube_video_id(raw_video) or raw_video
        self.live_chat_id = (cfg.get("live_chat_id") or "").strip()
        self.channel_id = (cfg.get("channel_id") or "").strip()
        # seconds between chat checks; 0 = YouTube's own suggestion
        self.poll_interval = poll_interval_setting(cfg.get("poll_interval_sec"))
        mode = (cfg.get("mode") or "").strip().lower()
        if mode in ("official", "api", "data"):
            self.mode = "official"
        elif mode in ("innertube", "unofficial", "web"):
            self.mode = "innertube"
        else:
            # Auto: prefer official when a real key is present
            self.mode = (
                "official"
                if self.api_key and not self.api_key.startswith("YOUR_")
                else "innertube"
            )
        self._task: Optional[asyncio.Task] = None
        self._stop = asyncio.Event()
        self._page_token = ""
        self._seen_ids: set[str] = set()
        self._seen_order: deque[str] = deque()      # the same ids, oldest first, so the OLDEST are forgotten (_remember)
        self._seen_max = 500
        # notes chat data YouTube added that Core doesn't read yet (data/youtube_new_fields.jsonl)
        self.scout = FieldScout()
        # reply thread id -> the Super Chat it belongs to, so replies can quote it
        self._superchats: OrderedDict[str, dict] = OrderedDict()
        self._superchats_max = 300
        # gift sender's name -> channel id, from the gift animation that comes with each Jewels gift
        self._gift_senders: OrderedDict[str, str] = OrderedDict()
        self._reached = False  # this attempt got as far as reading chat

    def can_send(self) -> tuple[bool, str]:
        """(can Core post into this live chat now, why not). Asked by main.py ``_post_reply``.
        Needs Connect YouTube (youtube.client_id / client_secret + the sign-in) and a live video."""
        auth = get_youtube_auth(self.config)
        if not auth.connected:
            return False, "YouTube is not connected (Settings → YouTube → Connect YouTube)"
        if not (self.live_chat_id or self.video_id):
            return False, "no live video set"
        return True, ""

    async def send_message(self, text: str, reply_to_message_id: str = "",
                           reply_to_user: str = "") -> bool:
        """Post ``text`` into the live chat with the YouTube Data API (liveChatMessages.insert,
        50 quota units each). YouTube chat has no reply threads, so ``reply_to_user`` is put in
        front as "@name". The chat id comes from ``youtube.live_chat_id`` / official mode, else
        is looked up from the live video once (YouTubeAuth.live_chat_id)."""
        auth = get_youtube_auth(self.config)
        name = (reply_to_user or "").strip().lstrip("@")
        if name and not text.lower().startswith("@" + name.lower()):
            text = f"@{name} {text}"
        chat_id = self.live_chat_id
        why = ""
        if not chat_id:
            chat_id, why = await auth.live_chat_id(self.video_id)
        ok = False
        if chat_id:
            # noted before posting: the next chat check may already carry the echo
            self._remember_sent(text)
            ok, why = await auth.send_chat(text, chat_id)
            if not ok:
                self._forget_sent(text)
        self.last_send_error = "" if ok else why
        if not ok:
            log.info("YouTube reply not posted, showing it on the overlay instead: %s", why)
        return ok

    async def start(self) -> None:
        """Check the settings, pick the mode and start the poll loop in the background."""
        if not self.video_id and not self.live_chat_id:
            log.warning("YouTube needs video_id (or live_chat_id) — adapter disabled")
            self._set_stopped("No YouTube live video set. Paste your live video link, then Connect.")
            return
        if self.mode == "official" and (
            not self.api_key or self.api_key.startswith("YOUR_")
        ):
            log.warning(
                "YouTube mode=official but api_key missing — falling back to innertube"
            )
            self.mode = "innertube"
        if self.mode == "innertube" and not self.video_id:
            log.warning("YouTube innertube mode needs video_id — adapter disabled")
            self._set_stopped("No YouTube live video set (a live chat id alone needs an API key).")
            return

        self._running = True
        self._stop.clear()
        name = f"youtube-{self.mode}"
        self._task = asyncio.create_task(self._loop(), name=name)
        log.info(
            "YouTube adapter starting (mode=%s, video_id=%s)",
            self.mode,
            self.video_id or "(live_chat_id only)",
        )

    async def stop(self) -> None:
        """Cancel the poll loop."""
        self._running = False
        self._set_stopped()
        self._stop.set()
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        log.info("YouTube adapter stopped")

    async def _loop(self) -> None:
        """Keep trying until chat is reachable: Core is often started before the stream is live."""
        delay = RETRY_FIRST
        while self._running:
            self._reached = False
            try:
                if self.mode == "official":
                    await self._loop_official()
                else:
                    await self._loop_innertube()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                reason = str(e) or type(e).__name__
                log.warning("YouTube chat error: %s", reason)
                self._set_retrying(f"YouTube chat error: {reason}.")
            if not self._running:
                break
            if self._reached:
                # the chat we were reading ended or broke: offline until it is reached again
                # (a short break inside stream.restart_grace_min still counts as the same stream)
                self.bus.report_live("youtube", False, "live chat ended")
                delay = RETRY_FIRST
            why = self.last_error or "YouTube chat isn't reachable yet."
            self._set_retrying(f"{why.rstrip('.')}. Trying again in {delay:.0f} s.")
            log.info("YouTube: trying again in %.0fs", delay)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=delay)
                break
            except asyncio.TimeoutError:
                pass
            delay = min(delay * 2, RETRY_MAX)

    # ------------------------------------------------------------------
    # Official Data API v3
    # ------------------------------------------------------------------

    async def _loop_official(self) -> None:
        """Find the liveChatId, then poll until stopped. Returning hands control back to _loop's retry."""
        interval = 5.0
        async with httpx.AsyncClient(timeout=20.0) as client:
            if not self.live_chat_id:
                try:
                    self.live_chat_id = await self._resolve_chat_id(client)
                except httpx.HTTPStatusError as e:
                    if quota_spent(e.response) and self._quota_fallback():
                        return
                    code = e.response.status_code
                    hint = " (check the API key and its daily quota)" if code in (400, 403) else ""
                    self._set_retrying(f"YouTube API answered {code}{hint}")
                    return
                except httpx.HTTPError as e:
                    self._set_retrying(f"Can't reach YouTube ({type(e).__name__})")
                    return
                if not self.live_chat_id:
                    log.warning(
                        "Could not resolve YouTube liveChatId for video %s (not live yet?)",
                        self.video_id,
                    )
                    self._set_retrying(
                        f"Video {self.video_id} has no live chat right now (not live yet, or chat is off)"
                    )
                    return
            log.info("YouTube official liveChatId=%s", self.live_chat_id)
            self._reached = True
            # reading the live chat = live (Core's stream start / end, core/stream_state.py)
            self.bus.report_live("youtube", True, "live chat")
            self._set_connected()
            failures = 0
            while self._running:
                try:
                    interval = await self._poll_official(client)
                    failures = 0
                    self._set_connected()
                except asyncio.CancelledError:
                    raise
                except _QuotaSpent:
                    if self._quota_fallback():
                        return                       # _loop starts again, now in innertube mode
                    raise
                except Exception as e:
                    failures += 1
                    log.warning("YouTube official poll error: %s", e)
                    self._set_retrying(f"YouTube chat poll failed: {e}")
                    interval = 8.0
                    if failures >= MAX_POLL_FAILURES:
                        return
                try:
                    await asyncio.wait_for(
                        self._stop.wait(), timeout=max(MIN_POLL_SEC, interval)
                    )
                    break
                except asyncio.TimeoutError:
                    pass

    def _quota_fallback(self) -> bool:
        """The daily quota ran out (helper scan 2026-12-17: chat was then dead for the rest of the stream): switch
        this run to the no-quota InnerTube mode when there is a video id to read, so chat keeps coming. The setting
        youtube.mode is not changed: the next start (or a settings save) tries official again. Returns False when
        there is no video id (only a live_chat_id), so the caller keeps retrying as before."""
        if not self.video_id:
            return False
        log.warning("YouTube API quota used up: reading chat the no-quota way (InnerTube) until Core restarts")
        self.mode = "innertube"
        self._set_retrying("YouTube API quota used up: switching to reading chat without the API")
        return True

    async def _resolve_chat_id(self, client: httpx.AsyncClient) -> str:
        """videos.list -> the video's activeLiveChatId ("" when it isn't live). Costs 1 quota unit."""
        r = await client.get(
            VIDEOS_URL,
            params={
                "part": "liveStreamingDetails",
                "id": self.video_id,
                "key": self.api_key,
            },
        )
        r.raise_for_status()
        items = r.json().get("items") or []
        if not items:
            return ""
        details = items[0].get("liveStreamingDetails") or {}
        return details.get("activeLiveChatId") or ""

    async def _poll_official(self, client: httpx.AsyncClient) -> float:
        """One liveChatMessages.list page; returns the seconds to wait before the next one."""
        params: dict[str, Any] = {
            "liveChatId": self.live_chat_id,
            "part": "snippet,authorDetails",
            "key": self.api_key,
            "maxResults": 200,
        }
        if self._page_token:
            params["pageToken"] = self._page_token
        r = await client.get(CHAT_URL, params=params)
        if quota_spent(r):
            raise _QuotaSpent("YouTube API daily quota used up")
        if r.status_code == 403:
            log.error("YouTube API 403 — check api_key / quota / liveChatId")
            raise RuntimeError("YouTube API answered 403 (check the API key and its daily quota)")
        r.raise_for_status()
        data = r.json()
        self._page_token = data.get("nextPageToken") or ""
        interval_ms = int(data.get("pollingIntervalMillis") or 5000)
        for item in data.get("items") or []:
            await self._on_official_item(item)
        return next_poll_delay(interval_ms / 1000.0, self.poll_interval, official=True)

    async def _on_official_item(self, item: dict) -> None:
        """One Data API chat item -> alert (memberships) and / or a ChatEvent (text, Super Chat / Sticker)."""
        mid = str(item.get("id") or "")
        if mid and mid in self._seen_ids:
            return
        snippet = item.get("snippet") or {}
        author = item.get("authorDetails") or {}
        is_member_event, alert = official_member_alert(snippet, author)
        if is_member_event:
            if mid:
                self._remember(mid)
            if alert:
                await self._emit_alert(**alert)
            # A milestone comment is something the viewer typed: keep it in chat too.
            if snippet.get("type") != "memberMilestoneChatEvent" or not (alert or {}).get("message"):
                return
            snippet = dict(snippet, textMessageDetails={"messageText": alert["message"]})
        ttd = snippet.get("textMessageDetails") or {}
        text = ttd.get("messageText") or snippet.get("displayMessage") or ""
        if not text:
            # a Super Chat / Sticker with no comment still belongs in chat
            d = snippet.get("superChatDetails") or snippet.get("superStickerDetails") or {}
            text = str(d.get("amountDisplayString") or "")
        name = author.get("displayName") or ""
        if not name or not text:
            return
        if mid:
            self._remember(mid)
        user = ChatUser(
            platform=Platform.YOUTUBE,
            id=str(author.get("channelId") or name),
            username=name,
            display_name=name,
            is_mod=bool(author.get("isChatModerator") or author.get("isChatOwner")),
            is_vip=bool(author.get("isChatSponsor")),
            is_subscriber=bool(author.get("isChatSponsor")),
            profile_image_url=best_photo(author.get("profileImageUrl") or "") or None,
        )
        # Super Chat / Super Sticker (superChatDetails / superStickerDetails; fanFundingEventDetails
        # is the old name, still read in case a channel gets it)
        paid = None
        currency = None
        is_paid = False
        paid_kind = None
        sticker_label = ""
        kind = snippet.get("type") or ""
        details = (snippet.get("superChatDetails") or snippet.get("superStickerDetails")
                   or snippet.get("fanFundingEventDetails") or {})
        if details.get("amountMicros"):
            try:
                paid = int(details["amountMicros"]) / 1_000_000.0
            except (TypeError, ValueError):
                paid = None
            currency = details.get("currency")
            is_paid = True
            paid_kind = "supersticker" if kind == "superStickerEvent" or "superStickerDetails" in snippet else "superchat"
        if paid_kind == "supersticker":
            # the Data API gives only the sticker's name, no picture
            meta = (snippet.get("superStickerDetails") or {}).get("superStickerMetadata") or {}
            sticker_label = str(meta.get("altText") or "").strip()
            text = (snippet.get("superStickerDetails") or {}).get("userComment") or (
                f"Super Sticker: {sticker_label}" if sticker_label else text)
        elif paid_kind == "superchat" and (snippet.get("superChatDetails") or {}).get("userComment"):
            text = snippet["superChatDetails"]["userComment"]
        log.debug("[YouTube] %s: %s", user.username, text)
        await self._emit(
            ChatEvent(
                platform=Platform.YOUTUBE,
                user=user,
                message=text,
                message_id=mid or None,
                paid_amount=paid,
                paid_currency=currency,
                is_paid=is_paid,
                raw=item,
                paid_kind=paid_kind,
                paid_label=sticker_label or None,
            )
        )

    # ------------------------------------------------------------------
    # InnerTube (no API key / no quota)
    # ------------------------------------------------------------------

    async def _loop_innertube(self) -> None:
        """Read the chat page once for a key + continuation token, then poll until the chat ends."""
        interval = 4.0
        async with httpx.AsyncClient(
            timeout=25.0, headers=BROWSER_HEADERS, follow_redirects=True
        ) as client:
            api_key, continuation, client_version = await self._bootstrap_innertube(
                client
            )
            if not api_key or not continuation:
                log.warning(
                    "YouTube innertube bootstrap failed for video %s "
                    "(is the stream live with chat enabled?)",
                    self.video_id,
                )
                self._set_retrying(
                    f"Can't open the live chat of video {self.video_id} (not live yet, chat off, or wrong video)"
                )
                return
            log.info("YouTube innertube ready (video=%s)", self.video_id)
            self._reached = True
            # reading the live chat = live (Core's stream start / end, core/stream_state.py)
            self.bus.report_live("youtube", True, "live chat")
            self._set_connected()
            failures = 0
            while self._running:
                try:
                    continuation, interval = await self._poll_innertube(
                        client, api_key, continuation, client_version
                    )
                    failures = 0
                    if not self.connected:
                        self._set_connected()
                    if not continuation:
                        log.warning("YouTube innertube continuation lost — reconnecting")
                        self._set_retrying("YouTube chat ended (stream over or restarted?)")
                        return
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    failures += 1
                    log.warning("YouTube innertube poll error: %s", e)
                    self._set_retrying(f"YouTube chat poll failed: {e}")
                    interval = 8.0
                    if failures >= MAX_POLL_FAILURES:
                        return
                try:
                    await asyncio.wait_for(
                        self._stop.wait(), timeout=max(MIN_POLL_SEC, interval)
                    )
                    break
                except asyncio.TimeoutError:
                    pass

    async def _bootstrap_innertube(
        self, client: httpx.AsyncClient
    ) -> tuple[str, str, str]:
        """
        Load the live chat page for the video and pull:
          - INNERTUBE_API_KEY
          - initial continuation token
          - client version (best-effort)
        """
        urls = [
            f"https://www.youtube.com/live_chat?v={self.video_id}&is_popout=1",
            f"https://www.youtube.com/watch?v={self.video_id}",
        ]
        api_key = ""
        continuation = ""
        client_version = "2.20240101.00.00"

        for url in urls:
            try:
                r = await client.get(url)
                if r.status_code != 200:
                    continue
                text = r.text
                # API key
                m = re.search(r'"INNERTUBE_API_KEY":\s*"([^"]+)"', text)
                if m:
                    api_key = m.group(1)
                m = re.search(r'"INNERTUBE_CONTEXT_CLIENT_VERSION":\s*"([^"]+)"', text)
                if m:
                    client_version = m.group(1)
                # Continuation — several shapes over time
                for pat in (
                    r'"continuation"\s*:\s*"([A-Za-z0-9_\-%]+)"',
                    r'"continuationCommand"\s*:\s*\{\s*"token"\s*:\s*"([^"]+)"',
                ):
                    m = re.search(pat, text)
                    if m:
                        continuation = m.group(1)
                        break
                # Prefer ytInitialData embedded continuation for live chat
                if not continuation:
                    m = re.search(
                        r"ytInitialData\s*=\s*(\{.+?\})\s*;\s*</script>",
                        text,
                        re.DOTALL,
                    )
                    if m:
                        try:
                            data = json.loads(m.group(1))
                            continuation = self._find_continuation(data) or ""
                        except json.JSONDecodeError:
                            pass
                if api_key and continuation:
                    return api_key, continuation, client_version
            except Exception as e:
                log.debug("innertube bootstrap via %s failed: %s", url, e)

        return api_key, continuation, client_version

    def _find_continuation(self, obj: Any, depth: int = 0) -> Optional[str]:
        """Search ytInitialData (at most 12 levels deep) for the first chat continuation token."""
        if depth > 12:
            return None
        if isinstance(obj, dict):
            if "continuation" in obj and isinstance(obj["continuation"], str):
                # Prefer live chat continuations (often long base64-ish)
                val = obj["continuation"]
                if len(val) > 20:
                    return val
            cmd = obj.get("continuationCommand")
            if isinstance(cmd, dict) and isinstance(cmd.get("token"), str):
                return cmd["token"]
            for v in obj.values():
                found = self._find_continuation(v, depth + 1)
                if found:
                    return found
        elif isinstance(obj, list):
            for v in obj:
                found = self._find_continuation(v, depth + 1)
                if found:
                    return found
        return None

    async def _poll_innertube(
        self,
        client: httpx.AsyncClient,
        api_key: str,
        continuation: str,
        client_version: str,
    ) -> tuple[str, float]:
        """One get_live_chat call: handle its actions, return (next continuation, seconds to wait)."""
        body = {
            "context": {
                "client": {
                    "clientName": "WEB",
                    "clientVersion": client_version,
                    "hl": "en",
                    "gl": "US",
                }
            },
            "continuation": continuation,
        }
        r = await client.post(
            INNERTUBE_CHAT_URL,
            params={"key": api_key},
            json=body,
            headers={**BROWSER_HEADERS, "Content-Type": "application/json"},
        )
        if r.status_code != 200:
            raise RuntimeError(f"YouTube answered HTTP {r.status_code}")
        data = r.json()
        next_cont = continuation
        interval = 4.0

        # continuationContents.liveChatContinuation is the usual shape
        cont_root = (
            (data.get("continuationContents") or {}).get("liveChatContinuation")
            or data.get("liveChatContinuation")
            or {}
        )
        actions = cont_root.get("actions") or []
        for action in actions:
            await self._on_innertube_action(action)

        # Next continuation + timeout hint
        for citem in cont_root.get("continuations") or []:
            timed = citem.get("timedContinuationData") or {}
            invalid = citem.get("invalidationContinuationData") or {}
            reload_ = citem.get("reloadContinuationData") or {}
            for block in (timed, invalid, reload_):
                tok = block.get("continuation")
                if tok:
                    next_cont = tok
                timeout_ms = block.get("timeoutMs")
                if timeout_ms is not None:
                    try:
                        interval = int(timeout_ms) / 1000.0
                    except (TypeError, ValueError):
                        pass

        return next_cont, next_poll_delay(interval, self.poll_interval)

    async def _on_innertube_action(self, action: dict) -> None:
        """One InnerTube action: removals, gifts, Jewels, memberships, then ordinary / paid chat lines."""
        self.scout.check_action(action)
        self._note_gift_sender(action)
        removed = youtube_removed(action)
        if removed:
            await self._emit_removed(**removed)
            return
        item = (action.get("addChatItemAction") or {}).get("item")
        if not item:
            replay = action.get("replayChatItemAction") or {}
            for sub in replay.get("actions") or []:
                self.scout.check_action(sub)
                item = (sub.get("addChatItemAction") or {}).get("item")
                if item:
                    break
        if not isinstance(item, dict):
            return
        self.scout.check_item(item)

        gift = item.get("liveChatSponsorshipsGiftPurchaseAnnouncementRenderer")
        if isinstance(gift, dict):
            await self._on_innertube_gift(gift)
            return
        jewels = item.get("giftMessageViewModel")
        if isinstance(jewels, dict):
            await self._on_innertube_jewels(jewels)
            return

        renderer = (
            item.get("liveChatTextMessageRenderer")
            or item.get("liveChatPaidMessageRenderer")
            or item.get("liveChatMembershipItemRenderer")
            or item.get("liveChatPaidStickerRenderer")
        )
        if not isinstance(renderer, dict):
            return

        mid = str(renderer.get("id") or "")
        if mid and mid in self._seen_ids:
            return
        if mid:
            self._remember(mid)

        author = renderer.get("authorName") or {}
        name = author.get("simpleText") or ""
        if not name and isinstance(author.get("runs"), list):
            name = "".join(r.get("text", "") for r in author["runs"])
        author_id = str(renderer.get("authorExternalChannelId") or name)

        text, emotes = runs_to_text_and_emotes(renderer.get("message") or {})
        sticker = item.get("liveChatPaidStickerRenderer")
        sticker_url = sticker_label = ""
        if isinstance(sticker, dict):
            # A Super Sticker has no typed text: the line is the sticker, drawn like an emote
            sticker_url, sticker_label = sticker_picture(sticker)
            token = ":" + (sticker_label or "Super Sticker") + ":"
            start = len(text) + (1 if text else 0)
            text = (text + " " if text else "") + token
            if sticker_url:
                emotes.append({"provider": "youtube", "id": "sticker", "name": token, "start": start,
                               "end": start + len(token) - 1, "url": sticker_url, "sticker": True})
        if "liveChatMembershipItemRenderer" in item and name:
            # New member: only headerSubtext ("Welcome to …!"). Milestone: headerPrimaryText
            # ("Member for 6 months") plus the viewer's own optional message.
            primary = self._runs_to_text(renderer.get("headerPrimaryText") or {})
            if primary:
                await self._emit_alert("member_milestone", username=name, display_name=name, user_id=author_id,
                                       months=_member_months(primary), message=text)
            else:
                level = _member_level(self._runs_to_text(renderer.get("headerSubtext") or {}))
                await self._emit_alert("member", username=name, display_name=name, user_id=author_id, item=level)
        if not name or not text:
            return

        badges: list[str] = []
        is_mod = is_owner = is_member = False
        for b in renderer.get("authorBadges") or []:
            tip = (
                (b.get("liveChatAuthorBadgeRenderer") or {}).get("tooltip") or ""
            ).lower()
            if "mod" in tip:
                is_mod = True
                badges.append("moderator")
            elif "owner" in tip:
                is_owner = True
                badges.append("broadcaster")
            elif "member" in tip or "sponsor" in tip:
                is_member = True
                badges.append("member")
            elif tip:
                badges.append(tip)

        for b in renderer.get("beforeContentButtons") or []:
            icon = str(((b or {}).get("buttonViewModel") or {}).get("iconName") or "")
            if icon and icon not in KNOWN_CHIPS:
                self.scout.note(f"chip:{icon}", item)
        # a reply to a Super Chat (YouTube's reply button): who and what it answers
        reply_to = None
        chip = reply_chip(renderer)
        if chip:
            parent = self._superchats.get(chip["thread"]) if chip["thread"] else None
            reply_to = dict(parent) if parent else {"user": chip["user"], "message": "", "message_id": ""}
            # like Twitch, drop a leading "@Name " (the "Replying to" line says who)
            head = reply_to["user"] + " "
            if text.startswith(head) and len(text) > len(head):
                n = len(head)
                text = text[n:]
                emotes = [dict(e, start=e["start"] - n, end=e["end"] - n) for e in emotes if e["start"] >= n]

        paid = None
        currency = None
        is_paid = "liveChatPaidMessageRenderer" in item or "liveChatPaidStickerRenderer" in item
        if is_paid and mid:
            thread = superchat_thread_id(renderer)
            if thread:
                self._superchats[thread] = {"user": name, "message": text[:200], "message_id": mid}
                while len(self._superchats) > self._superchats_max:
                    self._superchats.popitem(last=False)
        if is_paid:
            amt = renderer.get("purchaseAmountText") or {}
            amt_text = amt.get("simpleText") or ""
            if not amt_text and isinstance(amt.get("runs"), list):
                amt_text = "".join(r.get("text", "") for r in amt["runs"])
            paid, currency = parse_money(amt_text)
            currency = currency or None
            # Keep amount as display string in message prefix if parse fails
            if amt_text and not text.startswith(amt_text):
                prefix = f"[{amt_text}] "
                text = prefix + text
                emotes = [dict(e, start=e["start"] + len(prefix), end=e["end"] + len(prefix)) for e in emotes]

        user = ChatUser(
            platform=Platform.YOUTUBE,
            id=author_id or name,
            username=name,
            display_name=name,
            is_mod=is_mod or is_owner,
            is_vip=is_member,
            is_subscriber=is_member,
            badges=badges,
            profile_image_url=best_photo(renderer.get("authorPhoto") or {}) or None,
        )
        log.debug("[YouTube] %s: %s", user.username, text)
        await self._emit(
            ChatEvent(
                platform=Platform.YOUTUBE,
                user=user,
                message=text,
                message_id=mid or None,
                paid_amount=paid,
                paid_currency=currency,
                is_paid=is_paid,
                raw=renderer,
                emotes=emotes,
                reply_to=reply_to,
                paid_kind=("supersticker" if sticker is not None else "superchat") if is_paid else None,
                paid_image=sticker_url or None,
                paid_label=sticker_label or None,
            )
        )

    async def _on_innertube_gift(self, gift: dict) -> None:
        """'Gifted 5 memberships' banner. Recipients' redemption items are ignored."""
        mid = str(gift.get("id") or "")
        if mid and mid in self._seen_ids:
            return
        if mid:
            self._remember(mid)
        header = (gift.get("header") or {}).get("liveChatSponsorshipsHeaderRenderer") or {}
        author = header.get("authorName") or {}
        name = author.get("simpleText") or self._runs_to_text(author)
        if not name:
            return
        qty = _first_int(self._runs_to_text(header.get("primaryText") or {})) or 1
        author_id = str(gift.get("authorExternalChannelId") or "")
        await self._emit_alert("member_gift", username=name, display_name=name, user_id=author_id, qty=qty)

    def _note_gift_sender(self, action: dict) -> None:
        """The gift animation that comes with a Jewels gift names the sender's channel id
        (the gift chat line itself has only the name)."""
        w = (((action.get("updateOrAddInteractivityWidgetAction") or {}).get("widgetRenderer") or {})
             .get("interactivityWidgetRenderer") or {})
        if w.get("type") != "INTERACTIVITY_WIDGET_TYPE_GIFT":
            return
        body = json.dumps(w)
        cid = re.search(r'"liveChatAuthorExternalChannelId":\s*"([^"]+)"', body)
        who = re.search(r'"giftA11yLabel":\s*"(@?[^"\s]+) sent', body)
        if cid and who:
            self._gift_senders[who.group(1).lstrip("@").lower()] = cid.group(1)
            while len(self._gift_senders) > 100:
                self._gift_senders.popitem(last=False)

    async def _on_innertube_jewels(self, vm: dict) -> None:
        """A YouTube gift bought with Jewels ("@name sent Star" plus the gift's picture).
        YouTube gives no Jewel count, so it's listed by the gift's name."""
        mid = str(vm.get("id") or "")
        if mid and mid in self._seen_ids:
            return
        if mid:
            self._remember(mid)
        name = str((vm.get("authorName") or {}).get("content") or "").strip()
        said = str((vm.get("text") or {}).get("content") or "").strip()
        if not name or not said:
            return
        gift_name = said[5:].strip() if said.lower().startswith("sent ") else said
        image = _best_source((vm.get("giftImage") or {}).get("sources"))
        avatar = _best_source((((vm.get("authorAvatar") or {}).get("avatarViewModel") or {})
                               .get("image") or {}).get("sources"))
        author_id = self._gift_senders.get(name.lstrip("@").lower(), "")
        token = ":" + (gift_name or "gift") + ":"
        text = said + " " + token
        emotes = []
        if image:
            start = len(said) + 1
            emotes.append({"provider": "youtube", "id": "gift", "name": token, "start": start,
                           "end": start + len(token) - 1, "url": image, "gift": True})
        user = ChatUser(platform=Platform.YOUTUBE, id=author_id or name, username=name, display_name=name,
                        profile_image_url=best_photo(avatar) or None)
        await self._emit(ChatEvent(
            platform=Platform.YOUTUBE, user=user, message=text, message_id=mid or None, is_paid=True,
            raw=vm, emotes=emotes, paid_kind="jewels", paid_image=image or None, paid_label=gift_name or None,
        ))

    @staticmethod
    def _runs_to_text(node: Any) -> str:
        """Just the text of an InnerTube ``runs`` / ``simpleText`` node."""
        return runs_to_text_and_emotes(node)[0]

    def _remember(self, mid: str) -> None:
        """Mark a message id as handled, so overlapping poll pages don't show it twice."""
        if mid in self._seen_ids:
            return
        self._seen_ids.add(mid)
        self._seen_order.append(mid)
        # forget the oldest, never random ones (helper scan 2026-12-17: the old "drop half of a set" could forget
        # the newest ids, so an overlapping poll page showed those lines twice)
        while len(self._seen_order) > self._seen_max:
            self._seen_ids.discard(self._seen_order.popleft())


# ----------------------------------------------------------------------
# Message runs -> text + emote ranges
# ----------------------------------------------------------------------

def _best_source(sources: Any) -> str:
    """The widest url in a ``sources`` / ``thumbnails`` list, made https."""
    best, best_w = "", -1
    for t in sources or []:
        if isinstance(t, dict) and t.get("url"):
            w = int(t.get("width") or 0)
            if w > best_w:
                best, best_w = str(t["url"]), w
    if best.startswith("//"):
        best = "https:" + best
    return best


def sticker_picture(renderer: dict) -> tuple[str, str]:
    """Super Sticker -> (picture url, its name, e.g. "Dancing cat")."""
    st = renderer.get("sticker") or {}
    url = _best_source(st.get("thumbnails"))
    label = str((((st.get("accessibility") or {}).get("accessibilityData") or {}).get("label")) or "").strip()
    return url, label[:60]


def _emoji_image(emoji: dict) -> str:
    """The widest picture of an InnerTube emoji (same rule as _best_source)."""
    thumbs = ((emoji.get("image") or {}).get("thumbnails") or [])
    best = ""
    best_w = -1
    for t in thumbs:
        if isinstance(t, dict) and t.get("url"):
            w = int(t.get("width") or 0)
            if w > best_w:
                best, best_w = str(t["url"]), w
    if best.startswith("//"):
        best = "https:" + best
    return best


def runs_to_text_and_emotes(node: Any) -> tuple[str, list[dict]]:
    """InnerTube message runs -> (text, emotes).

    * Standard emoji (🍅, 🥖 ...) come through as the emoji character itself, so emoji
      reactions and the audience show them like on Twitch / Kick. Their ``emojiId`` is the
      character; before, the ``:shortcut:`` label was used, which nothing recognised.
    * YouTube's own and channel member emoji (``isCustomEmoji``) stay as their
      ``:shortcut:`` text and get an emote range with the image, same shape as the Twitch
      ranges (``start``/``end`` inclusive code points, ``provider: "youtube"``).
    """
    if not isinstance(node, dict):
        return "", []
    if "simpleText" in node:
        return str(node["simpleText"] or ""), []
    runs = node.get("runs")
    if not isinstance(runs, list):
        return "", []
    text = ""
    emotes: list[dict] = []
    for r in runs:
        if not isinstance(r, dict):
            continue
        if r.get("text"):
            text += str(r["text"])
            continue
        emoji = r.get("emoji")
        if not isinstance(emoji, dict):
            continue
        emoji_id = str(emoji.get("emojiId") or "")
        shortcuts = [str(s) for s in (emoji.get("shortcuts") or []) if s]
        custom = bool(emoji.get("isCustomEmoji")) or "/" in emoji_id or len(emoji_id) > 16
        if not custom and emoji_id:
            text += emoji_id
            continue
        label = shortcuts[0] if shortcuts else (":" + emoji_id.rsplit("/", 1)[-1] + ":" if emoji_id else ":emoji:")
        url = _emoji_image(emoji)
        start = len(text)
        text += label
        if url:
            emotes.append({
                "provider": "youtube",
                "id": emoji_id,
                "name": label,
                "start": start,
                "end": start + len(label) - 1,
                "url": url,
                "static_url": url,
                "animated": False,
            })
    return text, emotes
