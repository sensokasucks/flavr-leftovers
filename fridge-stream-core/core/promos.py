"""
Merch & sponsors: the streamer's own merch and their sponsors, shown on stream and in chat.

One short list of "promos" (Setup → Chat & viewers → Merch & sponsors, admin/promos.js). Each promo
is either ``merch`` (the streamer's own product) or a ``sponsor`` (paid: it ALWAYS carries an ad
label that can't be blank or turned off). From that one list a promo can:

  * show as a lower third on /overlay/promo.html: by itself on a timer while the streamer is live
    (the "rotation"), or when the Live controls card's Show is pressed
  * post a line in chat when the rotation shows it (``chat_with_rotation``, on by default; Sen
    2026-12-02), and answer ``!merch`` / ``!sponsor`` (command words are settings)
  * roll in the end credits under "Sponsored by" / "Merch" (``credits_list``, read by main.py
    _credits_extra and drawn by overlay/credits.js promoBlock)
  * go to the FlaVR Bot companion (``companion_list``, sent as the companion link's "promos"
    message, so its /merch and /sponsor answer while this PC is off)

Limits (Sen approved the defaults 2026-12-02) keep promos from burying the stream or chat. They
count every way a promo shows (rotation, Live card, chat posts):
  rotation.every_min 20     a rotation promo every N minutes while live
  rotation.show_sec 12      seconds a promo stays on screen
  rotation.skip_first_min 10 none in the first N minutes of a stream
  rotation.pause_after_big_min 5  hold off after a raid, a gift bomb or a big paid message
  limits.gap_min 8          at least N minutes between any two promos on screen
  limits.sponsor_per_hour 3 sponsor showings an hour, all sponsors together (each sponsor may
                            also have its own ``per_hour``)
  limits.chat_per_hour 4    chat posts an hour, command answers included
  limits.chat_min_lines 15  a timed chat post only after this many new chat lines since the last
  limits.command_cooldown_sec 60  !merch / !sponsor answer once per this many seconds
The Live card's Show can go past the on-screen limits (it asks first, then sends ``force``).

The rotation also waits while something else is on screen (main.py ``busy``: an alert playing,
a highlighted message, the credits roll) instead of covering it.

Saved in the ``promos:`` block of config.yaml (api/promo_routes.py merges it). Pictures are names
from Stored files (core/media_library.py); this board reports them for "Used by" and follows
renames / deletes (``media_refs`` / ``media_renamed`` / ``media_forgotten``).

Who calls it:
  main.py StreamCore            makes one (``self.promos``, ``core_state.promos``), runs ``run()``,
                                feeds ``note_chat`` / ``note_alert`` / ``handle_command`` and sets
                                ``on_change`` (/ws "promo" frame), ``on_chat`` (posts a line),
                                ``is_live`` / ``live_for`` and ``busy``
  api/promo_routes.py           the dashboard page and Live card
  api/server.py                 sends ``state()`` to a new /ws client
Nothing here touches the network; everything runs on Core's event loop.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import re
import time
from collections import deque
from datetime import date, datetime
from typing import Any, Awaitable, Callable, Deque, Dict, List, Optional, Tuple

log = logging.getLogger("core.promos")

KINDS = ("merch", "sponsor")
# The only ad labels a sponsor can carry (Setup page "Label" select; keep in step with admin/promos.js
# AD_LABELS). Anything else saved becomes "Ad", so a sponsor is never unlabelled.
AD_LABELS = ("Ad", "Sponsored", "Paid partnership")
ITEMS_MAX = 30          # promos kept in the list
NAME_MAX = 60
LINE_MAX = 200
CODE_MAX = 40
# YouTube live chat takes at most 200 characters, so every chat line is kept that short
CHAT_MAX = 200

DEFAULTS: Dict[str, Any] = {
    "enabled": False,
    "rotation": {"on": True, "every_min": 20, "show_sec": 12, "skip_first_min": 10,
                 "pause_after_big_min": 5},
    "limits": {"gap_min": 8, "sponsor_per_hour": 3, "chat_per_hour": 4, "chat_min_lines": 15,
               "command_cooldown_sec": 60},
    # Sen 2026-12-02: each timed promo also posts a line in chat (inside the limits above)
    "chat_with_rotation": True,
    # command words, without the "!" (main.py _on_chat hands unclaimed commands to handle_command)
    "commands": {"merch": "merch", "sponsor": "sponsor"},
    "items": [],
}
# (key, low, high) for every number setting; out-of-range values are clamped
NUMBERS = {
    "rotation": (("every_min", 3, 240), ("show_sec", 4, 120), ("skip_first_min", 0, 120),
                 ("pause_after_big_min", 0, 60)),
    "limits": (("gap_min", 0, 120), ("sponsor_per_hour", 0, 30), ("chat_per_hour", 0, 30),
               ("chat_min_lines", 0, 500), ("command_cooldown_sec", 0, 3600)),
}
# An alert counts as "big" (pauses the rotation) when it is one of these kinds, a gift of
# GIFT_BIG or more, or a paid one of BIG_AMOUNT or more in its own currency.
BIG_KINDS = {"raid", "hypetrain"}
GIFT_BIG = 5
BIG_AMOUNT = 20.0

_WORD_RE = re.compile(r"[^a-z0-9_]+")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_FILE_RE = re.compile(r"[^a-z0-9_-]+")


def _clip(value: Any, n: int) -> str:
    """``value`` as one line of at most ``n`` characters."""
    text = " ".join(str(value or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def _web_url(value: Any) -> str:
    """An http(s) link or "" (no javascript: / data: links reach an overlay or a chat)."""
    url = str(value or "").strip()
    return url[:400] if url.startswith(("https://", "http://")) and " " not in url else ""


def _day(value: Any) -> str:
    """A YYYY-MM-DD date that really exists, or ""."""
    text = str(value or "").strip()[:10]
    if not _DATE_RE.match(text):
        return ""
    try:
        date.fromisoformat(text)
    except ValueError:
        return ""
    return text


def _word(value: Any, fallback: str) -> str:
    """A command word: lower case, letters / digits / _ only, no "!"; ``fallback`` when empty."""
    w = _WORD_RE.sub("", str(value or "").lower().lstrip("!"))[:24]
    return w or fallback


def _num(value: Any, default: float, low: float, high: float) -> float:
    """A number clamped to low..high; ``default`` when it isn't one."""
    try:
        n = float(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, n))


def clean_item(src: Dict[str, Any], *, item_id: str = "") -> Dict[str, Any]:
    """One promo as saved: known fields only, strings clipped, links checked, dates checked.
    A sponsor's label is always one of AD_LABELS; merch never has one."""
    kind = str(src.get("kind") or "merch").lower()
    kind = kind if kind in KINDS else "merch"
    label = str(src.get("label") or "Ad")
    starts, ends = _day(src.get("starts")), _day(src.get("ends"))
    if starts and ends and ends < starts:
        starts, ends = ends, starts
    return {
        "id": _FILE_RE.sub("", str(item_id or src.get("id") or "").lower())[:24],
        "kind": kind,
        "name": _clip(src.get("name"), NAME_MAX),
        "line": _clip(src.get("line"), LINE_MAX),
        "link": _web_url(src.get("link")),
        "code": _clip(src.get("code"), CODE_MAX),
        # a name from Stored files (shown on the overlay); image_url is a web picture for Discord
        "picture": _FILE_RE.sub("", str(src.get("picture") or "").lower())[:80],
        "image_url": _web_url(src.get("image_url")),
        "qr": bool(src.get("qr", True)),
        "starts": starts,
        "ends": ends,
        "label": (label if label in AD_LABELS else "Ad") if kind == "sponsor" else "",
        # this promo's own on-screen cap an hour (0 = only the shared limits)
        "per_hour": int(_num(src.get("per_hour"), 0, 0, 30)),
        "rotation": bool(src.get("rotation", True)),
        "credits": bool(src.get("credits", True)),
        "discord": bool(src.get("discord", True)),
        "on": bool(src.get("on", True)),
    }


def read_settings(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """The whole ``promos:`` block of ``cfg`` with defaults filled in and every value cleaned."""
    raw = (cfg or {}).get("promos") or {}
    out: Dict[str, Any] = {"enabled": bool(raw.get("enabled", DEFAULTS["enabled"])),
                           "chat_with_rotation": bool(raw.get("chat_with_rotation",
                                                              DEFAULTS["chat_with_rotation"]))}
    for block, fields in NUMBERS.items():
        src = raw.get(block) if isinstance(raw.get(block), dict) else {}
        sec = {}
        for key, low, high in fields:
            sec[key] = int(_num(src.get(key), DEFAULTS[block][key], low, high))
        if block == "rotation":
            sec["on"] = bool(src.get("on", DEFAULTS["rotation"]["on"]))
        out[block] = sec
    cmds = raw.get("commands") if isinstance(raw.get("commands"), dict) else {}
    out["commands"] = {k: _word(cmds.get(k), DEFAULTS["commands"][k]) for k in KINDS}
    if out["commands"]["merch"] == out["commands"]["sponsor"]:
        out["commands"]["sponsor"] = DEFAULTS["commands"]["sponsor"] if out["commands"]["merch"] != "sponsor" else "ad"
    items, seen = [], set()
    for n, src in enumerate((raw.get("items") or [])[:ITEMS_MAX]):
        if not isinstance(src, dict):
            continue
        item = clean_item(src)
        if not item["name"]:
            continue
        if not item["id"] or item["id"] in seen:
            item["id"] = f"p{n + 1}"
            while item["id"] in seen:
                item["id"] += "x"
        seen.add(item["id"])
        items.append(item)
    out["items"] = items
    return out


def is_big_alert(payload: Dict[str, Any]) -> bool:
    """A raid, a Hype Train, a gift of GIFT_BIG or more, or a paid alert of BIG_AMOUNT or more
    (tests and follows never count). main.py _on_alert passes every alert here."""
    if not isinstance(payload, dict) or payload.get("is_test"):
        return False
    kind = str(payload.get("kind") or "")
    if kind in BIG_KINDS:
        return True
    try:
        qty = int(payload.get("qty") or 0)
    except (TypeError, ValueError):
        qty = 0
    if kind == "gift" and qty >= GIFT_BIG:
        return True
    try:
        amount = float(payload.get("amount") or 0)
    except (TypeError, ValueError):
        amount = 0.0
    if kind in ("bits", "kicks"):
        amount /= 100.0       # 100 bits / KICKs = 1 in the money units BIG_AMOUNT uses
    return amount >= BIG_AMOUNT


class PromoBoard:
    """The promo list, what is on the overlay now, the rotation timer and the limits.

    One instance on StreamCore (main.py) and core_state.promos. ``clock`` and ``today`` can be
    swapped in tests. Callbacks are set by main.py (see the module docstring).
    """

    def __init__(self, config: Optional[dict] = None, *, clock: Callable[[], float] = time.time,
                 today: Optional[Callable[[], str]] = None):
        self.clock = clock
        self.today = today or (lambda: datetime.now().date().isoformat())
        self.settings: Dict[str, Any] = read_settings({})
        self.current: Optional[Dict[str, Any]] = None       # the promo on screen (a copy + shown_at)
        self._show_ids = itertools.count(1)
        # (unix s, item id, kind) of every on-screen showing in the last hour
        self.shown_log: Deque[Tuple[float, str, str]] = deque(maxlen=200)
        self.chat_log: Deque[float] = deque(maxlen=200)     # unix s of every chat post
        self.lines_since_post = 10 ** 6                      # chat lines since the last post
        self.cooldown_until: Dict[str, float] = {}           # command word -> unix s
        self.next_at: float = 0.0                            # next rotation showing (unix s), 0 = not set
        self.paused = False                                  # Live card "Pause rotation"
        self.hold_until: float = 0.0                         # after a big alert
        self._turn = 0                                       # rotation position in the list
        # async (state) -> None: /ws {"type": "promo"} (main.py _send_promo)
        self.on_change: Optional[Callable[[Dict[str, Any]], Awaitable[None]]] = None
        # async (text) -> None: post a line in every chat (main.py _promo_chat)
        self.on_chat: Optional[Callable[[str], Awaitable[None]]] = None
        # (kind, text) -> None: a line in the Live page's Stream events (main.py: bus.note)
        self.on_note: Optional[Callable[[str], None]] = None
        # () -> seconds the stream has been live, or None when offline (main.py, core/stream_state.py)
        self.live_for: Callable[[], Optional[float]] = lambda: None
        # () -> "" or why the screen is taken: "alert" / "highlight" / "credits" (main.py)
        self.busy: Callable[[], str] = lambda: ""
        # (picture name) -> its /media url or "" (main.py: core/media_library.py)
        self.picture_url: Callable[[str], str] = lambda name: ""
        self.configure(config or {})

    # ── settings ──────────────────────────────────────────────────────

    def configure(self, config: dict) -> None:
        """Read the ``promos:`` block of the whole config (at start and after every save)."""
        self.settings = read_settings(config or {})
        if self.current and not self.settings["enabled"]:
            self.current = None
        if not self.settings["rotation"]["on"]:
            self.next_at = 0.0

    @property
    def enabled(self) -> bool:
        return bool(self.settings.get("enabled"))

    def find(self, item_id: str) -> Optional[Dict[str, Any]]:
        """The saved promo with that id, or None."""
        return next((i for i in self.settings["items"] if i["id"] == item_id), None)

    def running(self, kind: str = "") -> List[Dict[str, Any]]:
        """Promos switched on whose dates include today (an empty start / end = open), in list
        order; only one ``kind`` when given. An ended promo stays in the list but never runs."""
        today = self.today()
        out = []
        for item in self.settings["items"]:
            if not item["on"] or (kind and item["kind"] != kind):
                continue
            if item["starts"] and today < item["starts"]:
                continue
            if item["ends"] and today > item["ends"]:
                continue
            out.append(item)
        return out

    # ── limits ────────────────────────────────────────────────────────

    def _recent(self, now: float) -> List[Tuple[float, str, str]]:
        """Showings in the last hour."""
        return [s for s in self.shown_log if now - s[0] < 3600]

    def why_not_show(self, item: Dict[str, Any], now: Optional[float] = None) -> str:
        """"" when ``item`` may go on screen now, else the reason in plain words (the Live card
        shows it and asks "Show anyway?"). Checks the gap and the sponsor caps."""
        now = self.clock() if now is None else now
        lim = self.settings["limits"]
        recent = self._recent(now)
        if recent and lim["gap_min"] and now - recent[-1][0] < lim["gap_min"] * 60:
            wait = int(lim["gap_min"] * 60 - (now - recent[-1][0]))
            return f"the last promo was less than {lim['gap_min']} minutes ago (wait {wait // 60}:{wait % 60:02d})"
        if item["kind"] == "sponsor":
            sponsors = [s for s in recent if s[2] == "sponsor"]
            if len(sponsors) >= lim["sponsor_per_hour"]:
                return f"sponsors were already on {len(sponsors)} times this hour (limit {lim['sponsor_per_hour']})"
            own = [s for s in recent if s[1] == item["id"]]
            if item["per_hour"] and len(own) >= item["per_hour"]:
                return f"{item['name']} was already on {len(own)} times this hour (its limit is {item['per_hour']})"
        return ""

    def why_not_chat(self, now: Optional[float] = None, *, timed: bool = False) -> str:
        """"" when Core may post a promo line in chat now. ``timed`` (the rotation's post) also
        needs ``chat_min_lines`` new chat lines since the last post; command answers don't."""
        now = self.clock() if now is None else now
        lim = self.settings["limits"]
        hour = [t for t in self.chat_log if now - t < 3600]
        if len(hour) >= lim["chat_per_hour"]:
            return f"already {len(hour)} promo posts in chat this hour (limit {lim['chat_per_hour']})"
        if timed and self.lines_since_post < lim["chat_min_lines"]:
            return f"only {self.lines_since_post} new chat lines since the last post (needs {lim['chat_min_lines']})"
        return ""

    # ── chat text ─────────────────────────────────────────────────────

    @staticmethod
    def chat_text(item: Dict[str, Any]) -> str:
        """The chat line for one promo, at most CHAT_MAX characters. A sponsor starts with its
        label in brackets ("[Ad] ..."); its line is pasted as given, never reworded."""
        bits = []
        if item["kind"] == "sponsor":
            bits.append(f"[{item['label'] or 'Ad'}]")
        bits.append(f"{item['name']}:" if item["line"] else item["name"])
        if item["line"]:
            bits.append(item["line"])
        if item["code"] and item["code"].lower() not in item["line"].lower():
            bits.append(f"Code {item['code']}")
        tail = f"→ {item['link']}" if item["link"] else ""
        text = " ".join(bits)
        room = CHAT_MAX - (len(tail) + 1 if tail else 0)
        if len(text) > room:
            # keep the label, name and code; shorten the line itself
            text = _clip(text, max(20, room))
        return (text + " " + tail).strip() if tail else text

    def command_text(self, kind: str) -> str:
        """The answer to !merch / !sponsor: the one running promo of that kind, or a short list of
        names and links when there are several. "" when none is running."""
        items = self.running(kind)
        if not items:
            return ""
        if len(items) == 1:
            return self.chat_text(items[0])
        head = "[Ad] Sponsors:" if kind == "sponsor" else "Merch:"
        parts = []
        for i in items:
            label = f"{i['name']}" + (f" (code {i['code']})" if i["code"] and kind == "sponsor" else "")
            parts.append(label + (f" {i['link']}" if i["link"] else ""))
        text = head + " " + " · ".join(parts)
        return text if len(text) <= CHAT_MAX else _clip(text, CHAT_MAX)

    # ── showing ───────────────────────────────────────────────────────

    def public(self, item: Dict[str, Any]) -> Dict[str, Any]:
        """What the overlay needs for one promo (no settings it doesn't use)."""
        keys = ("id", "kind", "name", "line", "link", "code", "qr", "label")
        out = {k: item.get(k) for k in keys}
        out["picture_url"] = self.picture_url(item["picture"]) if item.get("picture") else ""
        return out

    def show(self, item_id: str, *, by: str = "dashboard", force: bool = False) -> Tuple[bool, str]:
        """Put one promo on screen. Returns (ok, why not). ``force`` (the Live card after "Show
        anyway?") skips the limits; the feature being off or the promo not running never passes."""
        if not self.enabled:
            return False, "Merch & sponsors is off"
        item = self.find(item_id)
        if item is None or item not in self.running():
            return False, "That promo isn't running today"
        now = self.clock()
        if not force:
            why = self.why_not_show(item, now)
            if why:
                return False, why
        shown = self.public(item)
        shown["show_id"] = next(self._show_ids)
        shown["shown_at"] = now
        shown["by"] = by
        self.current = shown
        self.shown_log.append((now, item["id"], item["kind"]))
        if callable(self.on_note):
            self.on_note(f"Promo on screen: {'[' + item['label'] + '] ' if item['label'] else ''}{item['name']} ({by})")
        return True, ""

    def hide(self) -> None:
        """Take the promo off screen (Live card "Hide now", or its time is up)."""
        self.current = None

    def skip(self) -> None:
        """Live card "Skip": the rotation's next promo is passed over and the timer starts again."""
        self._turn += 1
        self.next_at = self.clock() + self.settings["rotation"]["every_min"] * 60

    def next_up(self) -> Optional[Dict[str, Any]]:
        """The promo the rotation will try next (running, in the rotation), or None."""
        pool = [i for i in self.running() if i["rotation"]]
        return pool[self._turn % len(pool)] if pool else None

    async def post_chat(self, text: str, *, timed: bool = False, force: bool = False) -> Tuple[bool, str]:
        """Post one promo line in every chat through main.py (``on_chat``), inside the chat limits
        unless ``force`` (the Live card's "Post in chat" after asking)."""
        if not text:
            return False, "Nothing to post"
        now = self.clock()
        if not force:
            why = self.why_not_chat(now, timed=timed)
            if why:
                return False, why
        if not callable(self.on_chat):
            return False, "Chat posting isn't ready"
        self.chat_log.append(now)
        self.lines_since_post = 0
        await self.on_chat(text)
        return True, ""

    # ── inputs from main.py ───────────────────────────────────────────

    def note_chat(self) -> None:
        """One ordinary chat line arrived (main.py _on_chat): counts toward ``chat_min_lines``."""
        self.lines_since_post += 1

    def note_alert(self, payload: Dict[str, Any]) -> None:
        """Every alert (main.py _on_alert): a big one holds the rotation for pause_after_big_min."""
        mins = self.settings["rotation"]["pause_after_big_min"]
        if mins and is_big_alert(payload):
            self.hold_until = max(self.hold_until, self.clock() + mins * 60)

    def command_kind(self, word: str) -> str:
        """"merch" / "sponsor" when ``word`` (without "!") is one of the command words, else ""."""
        word = (word or "").lower()
        for kind, w in self.settings["commands"].items():
            if word == w:
                return kind
        return ""

    def handle_command(self, word: str) -> Tuple[bool, str]:
        """A chat command nobody else took (main.py _on_chat). Returns (taken, answer). Taken but no
        answer = the command is ours but cooling down, over the chat limit, or nothing runs."""
        if not self.enabled:
            return False, ""
        kind = self.command_kind(word)
        if not kind:
            return False, ""
        now = self.clock()
        if now < self.cooldown_until.get(kind, 0.0):
            return True, ""
        text = self.command_text(kind)
        if not text or self.why_not_chat(now):
            return True, ""
        self.cooldown_until[kind] = now + self.settings["limits"]["command_cooldown_sec"]
        self.chat_log.append(now)
        self.lines_since_post = 0
        return True, text

    # ── the timer ─────────────────────────────────────────────────────

    async def tick(self) -> None:
        """One step of the timer (``run`` calls it every second; tests call it by hand):
        hide a promo whose time is up, then maybe start the next rotation showing."""
        now = self.clock()
        rot = self.settings["rotation"]
        changed = False
        if self.current and now - float(self.current.get("shown_at") or 0) >= rot["show_sec"]:
            self.current = None
            changed = True
        live = self.live_for()
        if not (self.enabled and rot["on"]) or live is None:
            self.next_at = 0.0
        elif not self.current and not self.paused and now >= self.hold_until:
            if not self.next_at:
                # first chance: after skip_first_min of the stream, or one gap from now
                self.next_at = now + max(0.0, rot["skip_first_min"] * 60 - live)
            if now >= self.next_at and live >= rot["skip_first_min"] * 60 and not self.busy():
                pool = [i for i in self.running() if i["rotation"]]
                picked = None
                for step in range(len(pool)):
                    item = pool[(self._turn + step) % len(pool)]
                    if not self.why_not_show(item, now):
                        picked = item
                        self._turn += step + 1
                        break
                if picked is not None and self.show(picked["id"], by="rotation")[0]:
                    changed = True
                    if self.settings["chat_with_rotation"]:
                        ok, why = await self.post_chat(self.chat_text(picked), timed=True)
                        if not ok:
                            log.debug("promo chat post skipped: %s", why)
                # try again after one interval whether or not something was allowed on
                self.next_at = now + rot["every_min"] * 60
        if changed:
            await self.changed()

    async def run(self, stop: Optional[asyncio.Event] = None) -> None:
        """The timer loop (main.py starts it as a task)."""
        while not (stop and stop.is_set()):
            await asyncio.sleep(1.0)
            try:
                await self.tick()
            except Exception:
                log.exception("promo timer failed")

    # ── views ─────────────────────────────────────────────────────────

    def state(self) -> Dict[str, Any]:
        """The /ws "promo" frame: what the overlay draws (``current``) and whether the feature is on."""
        return {"enabled": self.enabled, "current": self.current}

    def live_card(self) -> Dict[str, Any]:
        """Everything the Live controls card shows (api/promo_routes.py GET /api/admin/promos/live)."""
        now = self.clock()
        recent = self._recent(now)
        nxt = self.next_up()
        lim = self.settings["limits"]
        return {
            "enabled": self.enabled,
            "current": self.current,
            "running": [{**self.public(i), "shown_this_hour": sum(1 for s in recent if s[1] == i["id"]),
                         "per_hour": i["per_hour"], "why_not": self.why_not_show(i, now)} for i in self.running()],
            "next": {"id": nxt["id"], "name": nxt["name"], "kind": nxt["kind"],
                     "in_sec": max(0, int(self.next_at - now)) if self.next_at else None} if nxt else None,
            "rotation_on": self.settings["rotation"]["on"],
            "paused": self.paused,
            "hold_sec": max(0, int(self.hold_until - now)),
            "live": self.live_for() is not None,
            "busy": self.busy(),
            "sponsor_shows": sum(1 for s in recent if s[2] == "sponsor"),
            "sponsor_limit": lim["sponsor_per_hour"],
            "chat_posts": sum(1 for t in self.chat_log if now - t < 3600),
            "chat_limit": lim["chat_per_hour"],
            "sponsor_today": bool(self.running("sponsor")),
        }

    def credits_list(self) -> List[Dict[str, Any]]:
        """Promos for the end credits' "Sponsored by" / "Merch" sections: running today with the
        End credits tick. Sponsors first. Empty while the feature is off."""
        if not self.enabled:
            return []
        items = [i for i in self.running() if i["credits"]]
        items.sort(key=lambda i: 0 if i["kind"] == "sponsor" else 1)
        return [{"kind": i["kind"], "name": i["name"], "label": i["label"], "code": i["code"],
                 "link": i["link"].split("://", 1)[-1]} for i in items]

    def companion_list(self) -> Dict[str, Any]:
        """The companion link's "promos" message (FlaVR Bot /merch and /sponsor). Only promos with
        the Discord bots tick, running today; ``enabled`` false = the bot answers "none"."""
        items = [i for i in self.running() if i["discord"]] if self.enabled else []
        keys = ("id", "kind", "name", "line", "link", "code", "label", "image_url", "starts", "ends")
        return {"enabled": self.enabled, "items": [{k: i[k] for k in keys} for i in items]}

    async def changed(self) -> None:
        """Broadcast the overlay state (after show / hide / a save)."""
        if callable(self.on_change):
            try:
                await self.on_change(self.state())
            except Exception:
                log.exception("promo broadcast failed")

    # ── Stored files (api/admin_routes.py _media_users) ───────────────

    def media_refs(self) -> List[Dict[str, str]]:
        """Pictures this list uses, for the Stored files page's "Used by"."""
        return [{"name": i["picture"], "overlay": "promos", "slot": i["name"], "kind": "picture"}
                for i in self.settings["items"] if i["picture"]]

    def rename_picture(self, old: str, new: Optional[str]) -> List[Dict[str, Any]]:
        """Items with ``old`` as their picture changed to ``new`` (None = picture removed).
        Returns the new item list (the caller saves it into config.yaml)."""
        items = []
        for i in self.settings["items"]:
            i = dict(i)
            if i["picture"] == old:
                i["picture"] = new or ""
            items.append(i)
        return items
