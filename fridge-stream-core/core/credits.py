"""End-credits unique-chatter roll.

Listens to Core's ChatEvent bus (same adapters as chat overlay). Opt-in via
credits.enabled. Overlay: /overlay/credits.html
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

from core.models import ChatEvent
from core.cast import CastBoard, JOB_MAX, clamp_job, parse_identity, parse_quoted_args
from core.credits_theme import LOOK_DEFAULTS, PLAY_MODES, sanitize_look

log = logging.getLogger("core.credits")


# credits: keys that configure the engine, not the look.
ENGINE_KEYS = (
    "enabled",
    "ignore_usernames",
    "ignore_own_channel",
    "min_message_length",
    "session_file",
    "command_permission",
)

# Bots left off the roll when ``credits.ignore_usernames`` is empty (config.py DEFAULTS has its own list).
DEFAULT_IGNORE = [
    "nightbot",
    "streamelements",
    "streamlabs",
    "moobot",
    "fossabot",
    "wizebot",
    "sery_bot",
    "commanderroot",
    "soundalerts",
    "kofistreambot",
    "own3d",
]


@dataclass
class Chatter:
    """One chatter in this session's credits (one per platform + username). Saved in the session file."""
    platform: str
    username: str
    display_name: str
    first_seen: float
    last_seen: float
    messages: int = 1
    color: Optional[str] = None
    is_mod: bool = False
    is_vip: bool = False
    is_subscriber: bool = False
    is_paid: bool = False
    ticked: bool = False     # Credits list: thanked / shouted out already

    @property
    def key(self) -> str:
        """"platform:username", the dict key in ``CreditsEngine.chatters``."""
        return f"{self.platform}:{self.username}"

    def to_dict(self) -> dict:
        # by hand: dataclasses.asdict deep-copies and is slow for 20k chatters
        return {
            "platform": self.platform,
            "username": self.username,
            "display_name": self.display_name,
            "first_seen": self.first_seen,
            "last_seen": self.last_seen,
            "messages": self.messages,
            "color": self.color,
            "is_mod": self.is_mod,
            "is_vip": self.is_vip,
            "is_subscriber": self.is_subscriber,
            "is_paid": self.is_paid,
            "ticked": self.ticked,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Chatter":
        """Rebuild a Chatter from the session file (missing fields get safe defaults)."""
        return cls(
            platform=str(data.get("platform") or ""),
            username=str(data.get("username") or ""),
            display_name=str(data.get("display_name") or data.get("username") or ""),
            first_seen=float(data.get("first_seen") or 0),
            last_seen=float(data.get("last_seen") or 0),
            messages=int(data.get("messages") or 1),
            color=data.get("color"),
            is_mod=bool(data.get("is_mod")),
            is_vip=bool(data.get("is_vip")),
            is_subscriber=bool(data.get("is_subscriber")),
            is_paid=bool(data.get("is_paid")),
            ticked=bool(data.get("ticked")),
        )


class CreditsEngine:
    """The Core Credits roll: who chatted this session, plus the movie-style cast (core/cast.py).

    One instance in main.py; the chat handler calls ``ingest`` for every line, the admin
    Credits pages and /overlay/credits.html read ``snapshot()``. The session lives in
    data/credits_session.json and survives restarts until the streamer resets it.
    """
    def __init__(self, config: dict, root: Path):
        self.root = root
        self.enabled = False
        self.ignore: set[str] = set()
        self.min_len = 1
        self.chatters: dict[str, Chatter] = {}
        self.started_at = time.time()
        self._dirty = False
        self.theme: dict[str, Any] = dict(LOOK_DEFAULTS)
        self.play: dict[str, Any] = {
            "playing": True,
            "mode": "loop",
            "freeze": False,
            "frozen_roster": None,
            "generation": 0,
        }
        self.session_path = root / "data" / "credits_session.json"
        # Chatters the streamer highlighted on stream this session (core/highlights.py), by
        # "platform:username" -> {"quote": '"short quote"', "at": unix seconds}, oldest first.
        # Saved in the session file; the cast puts them in a "Featured" section.
        self.featured: dict[str, dict] = {}
        self.cast = CastBoard(root, allow_alert_groups=True)
        self.command_permission = "mod"
        # Optional hook (main.py): chat games' {"titles": {chatter key: title}, "rating_line": str}
        self.extra: Optional[Callable[[], dict]] = None
        self.configure(config)
        self.load()

    def configure(self, config: dict) -> None:
        """Apply the ``credits:`` config block (start, and live on every save).

        Engine keys (ENGINE_KEYS) drive the roll; every other key is treated as look (theme).
        The streamer's own Kick / Twitch channel is added to the ignore list unless turned off.
        """
        cfg = config.get("credits") or {}
        self.enabled = bool(cfg.get("enabled"))
        ignore = list(cfg.get("ignore_usernames") or DEFAULT_IGNORE)
        if cfg.get("ignore_own_channel", True):
            for key, field in (("kick", "channel_slug"), ("twitch", "channel")):
                val = (config.get(key) or {}).get(field) or ""
                if val and not str(val).upper().startswith("YOUR_"):
                    ignore.append(val)
        self.ignore = {n.lower().strip() for n in ignore if n}
        self.min_len = max(0, int(cfg.get("min_message_length") or 1))
        session = cfg.get("session_file") or "data/credits_session.json"
        path = Path(session)
        self.session_path = path if path.is_absolute() else self.root / path
        # Every non-engine key is look: newer overlay keys survive a restart
        # even before LOOK_DEFAULTS knows about them.
        look = sanitize_look({k: v for k, v in cfg.items() if k not in ENGINE_KEYS})
        self.theme = {**LOOK_DEFAULTS, **look}
        perm = str(cfg.get("command_permission") or "mod").lower()
        self.command_permission = perm if perm in ("public", "mod", "admin") else "mod"
        sid = str(self.theme.get("style_id") or cfg.get("style_id") or "names")
        self.cast.set_style(sid)
        self.theme["style_id"] = self.cast.style_id
        self.theme["style"] = self.cast.get_style().get("style") or "names"
        if self.theme.get("mode") in PLAY_MODES:
            self.play["mode"] = self.theme["mode"]
        log.info("Credits %s — %s unique", "on" if self.enabled else "off", len(self.chatters))

    def load(self) -> None:
        """Read the saved session (start time + chatters); a missing or broken file is ignored."""
        if not self.session_path.exists():
            return
        try:
            data = json.loads(self.session_path.read_text(encoding="utf-8"))
        except Exception:
            log.exception("credits session unreadable")
            return
        self.started_at = float(data.get("started_at") or self.started_at)
        feat = data.get("featured")
        if isinstance(feat, dict):
            self.featured = {str(k): dict(v) for k, v in feat.items() if isinstance(v, dict)}
        for item in data.get("chatters") or []:
            try:
                c = Chatter.from_dict(item)
                if c.username:
                    self.chatters[c.key] = c
            except Exception:
                continue

    def save(self) -> None:
        """Write the session now, on the calling thread."""
        self._dirty = False
        self._write(self.started_at, list(self.chatters.values()), dict(self.featured))

    def _write(self, started_at: float, chatters: list, featured: Optional[dict] = None) -> None:
        """Compact JSON (no indent: with indent Python falls back to its slow encoder), written
        to a temporary file and swapped in so a crash never leaves half a file."""
        self.session_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "started_at": started_at,
            "saved_at": time.time(),
            "chatters": [c.to_dict() for c in chatters],
            "featured": featured or {},
        }
        tmp = self.session_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
        tmp.replace(self.session_path)

    def save_if_dirty(self) -> None:
        """``save()`` only when something changed."""
        if self._dirty:
            self.save()

    async def save_if_dirty_async(self) -> None:
        """The periodic save, off the event loop: chat keeps flowing while 20k names are written."""
        if not self._dirty:
            return
        self._dirty = False
        try:
            await asyncio.to_thread(self._write, self.started_at, list(self.chatters.values()),
                                    dict(self.featured))
        except Exception:
            self._dirty = True
            raise

    def ingest(self, event: ChatEvent, *, force: bool = False) -> Optional[Chatter]:
        """Count one chat line. Returns the Chatter only when this is someone new, else None.

        Skipped when credits are off (unless ``force``), for ignored names, and for lines
        shorter than ``min_message_length``.
        """
        if not self.enabled and not force:
            return None
        user = event.user
        if not user.username or user.username in self.ignore:
            return None
        msg = (event.message or "").strip()
        if len(msg) < self.min_len:
            return None
        plat = event.platform.value if hasattr(event.platform, "value") else str(event.platform)
        key = f"{plat}:{user.username}"
        now = event.timestamp or time.time()
        paid = bool(getattr(event, "is_paid", False))
        existing = self.chatters.get(key)
        if existing:
            existing.last_seen = now
            existing.messages += 1
            if user.display_name:
                existing.display_name = user.display_name
            if user.color:
                existing.color = user.color
            existing.is_mod = existing.is_mod or user.is_mod
            existing.is_vip = existing.is_vip or user.is_vip
            existing.is_subscriber = existing.is_subscriber or user.is_subscriber
            existing.is_paid = existing.is_paid or paid
            self._dirty = True
            return None
        chatter = Chatter(
            platform=plat,
            username=user.username,
            display_name=user.display_name or user.username,
            first_seen=now,
            last_seen=now,
            messages=1,
            color=user.color,
            is_mod=user.is_mod,
            is_vip=user.is_vip,
            is_subscriber=user.is_subscriber,
            is_paid=paid,
        )
        self.chatters[key] = chatter
        self._dirty = True
        log.debug("Credits new chatter [%s] %s", plat, chatter.display_name)
        return chatter

    def forget(self, platform: str, *names: str) -> bool:
        """Take a chatter off the roll (red-flagged). ``platform`` "" = every platform."""
        want = {str(n).lower().strip() for n in names if n}
        drop = [
            k for k, c in self.chatters.items()
            if (not platform or c.platform == platform)
            and want & {c.username.lower(), (c.display_name or "").lower()}
        ]
        for k in drop:
            del self.chatters[k]
            self.featured.pop(k, None)
        if drop:
            self._dirty = True
        return bool(drop)

    def reset(self) -> None:
        """Start a new session: empty roll, new start time (which also reshuffles the cast), saved at once."""
        self.chatters.clear()
        self.featured.clear()
        self.started_at = time.time()
        self.play["frozen_roster"] = None
        self.play["freeze"] = False
        self._dirty = True
        self.save()

    def list_chatters(self, sort: str = "first_seen") -> list[Chatter]:
        """Chatters sorted by "name", "last_seen", "messages" (most first) or "first_seen" (default)."""
        items = list(self.chatters.values())
        if sort == "name":
            items.sort(key=lambda c: c.display_name.lower())
        elif sort == "last_seen":
            items.sort(key=lambda c: c.last_seen)
        elif sort == "messages":
            items.sort(key=lambda c: (-c.messages, c.first_seen))
        else:
            items.sort(key=lambda c: c.first_seen)
        return items

    def snapshot(self) -> dict:
        """What the credits overlay draws: chatters, counts, chat-game titles and the cast.

        While frozen, the roster captured at freeze time is returned instead.
        """
        sort = self.theme.get("sort") or "first_seen"
        if self.play.get("freeze") and self.play.get("frozen_roster"):
            return self.play["frozen_roster"]
        items = self.list_chatters(sort)
        by: dict[str, int] = {}
        for c in items:
            by[c.platform] = by.get(c.platform, 0) + 1
        snap = {
            "started_at": self.started_at,
            "count": len(items),
            "by_platform": by,
            "enabled": self.enabled,
            "chatters": [c.to_dict() for c in items],
        }
        extra = {}
        if callable(self.extra):
            try:
                extra = self.extra() or {}
            except Exception:
                log.exception("credits extra hook failed")
        # Highlighted on stream: the cast's "Featured" section (core/cast.py) reads these
        for c, d in zip(items, snap["chatters"]):
            feat = self.featured.get(c.key)
            if feat:
                d["featured"] = True
                d["featured_quote"] = str(feat.get("quote") or "")
                d["featured_at"] = float(feat.get("at") or 0)
        titles = extra.get("titles") or {}
        if titles:
            for c, d in zip(items, snap["chatters"]):
                if titles.get(c.key):
                    d["title_note"] = titles[c.key]
        if extra.get("rating_line"):
            snap["rating_line"] = str(extra["rating_line"])
        # Merch & sponsors (core/promos.py credits_list via main.py _credits_extra): the
        # "Sponsored by" / "Merch" sections overlay/credits.js promoBlock draws before the footer
        if extra.get("promos"):
            snap["promos"] = list(extra["promos"])
        return self.cast.decorate(snap, self.started_at)

    def public_play(self) -> dict:
        """The play state for the overlay / API, without the (large) frozen roster."""
        return {k: v for k, v in self.play.items() if k != "frozen_roster"}

    def set_play(self, body: dict[str, Any]) -> dict:
        """Playback controls from the dashboard: playing, mode, freeze (take a fixed roster) and restart.

        ``generation`` goes up on restart; the overlay starts the roll over when it sees a new one.
        """
        if "playing" in body:
            self.play["playing"] = bool(body["playing"])
        if body.get("mode") in PLAY_MODES:
            self.play["mode"] = body["mode"]
            self.theme["mode"] = body["mode"]
        if "freeze" in body:
            freeze = bool(body["freeze"])
            self.play["freeze"] = freeze
            if freeze:
                self.play["frozen_roster"] = None
                self.play["frozen_roster"] = self.snapshot()
            else:
                self.play["frozen_roster"] = None
        if body.get("restart"):
            self.play["generation"] = int(self.play.get("generation") or 0) + 1
        return self.public_play()

    def apply_theme(self, body: dict[str, Any]) -> dict:
        """Change look keys live (not saved here). A ``style_id`` also switches the cast style."""
        body.pop("persist", None)   # the admin route decides about saving
        body = sanitize_look(body)
        if "style_id" in body and self.cast:
            sid = self.cast.set_style(str(body.get("style_id") or "names"))
            body["style_id"] = sid
            body["style"] = self.cast.get_style().get("style") or "names"
        for k, v in body.items():
            self.theme[k] = v
        return self.theme

    def note_alert(self, kind: str, platform: str, username: str) -> None:
        """An alert happened (raid, follow, sub, paid ...): tag the chatter for the cast groups."""
        self.cast.tag_alert(kind, platform, username)

    def feature(self, platform: str, username: str, display_name: str = "", quote: str = "") -> bool:
        """The streamer highlighted this chatter's message on stream (core/highlights.py, called
        by main.py _credits_featured). They get a place in the credits' "Featured" section; a
        later highlight of the same chatter keeps the first quote. Returns True when they are new."""
        user = (username or "").strip()
        if not user:
            return False
        key = f"{(platform or '').lower()}:{user}"
        if key in self.featured:
            return False
        self.featured[key] = {"quote": str(quote or "")[:60], "at": time.time()}
        self._dirty = True
        return True

    def apply_credit_command(self, raw_message: str, default_platform: str, set_by: str) -> str:
        """Handle !credit "name" "job" / !credit "name" clear / !credit "name". Returns the chat reply."""
        # strip command token
        text = raw_message or ""
        text = text.split(None, 1)[1] if text.split() else ""
        parts = parse_quoted_args(text)
        if not parts or not parts[0]:
            return 'Usage: !credit "name" "job title"   or   !credit "name" clear'
        plat, user = parse_identity(parts[0], default_platform)
        if not user:
            return "Need a name in quotes."
        if len(parts) == 1:
            ov = self.cast.find_override(plat, user)
            if ov:
                return f"{user} is pinned as {ov.get('job')}"
            return f"{user} has no pinned job"
        second = parts[1].strip()
        if second.lower() == "clear":
            self.cast.unpin(plat, user)
            return f"Cleared credit pin for {user}"
        job = clamp_job(second)
        if not job:
            return "Job title is empty."
        if len(second) > JOB_MAX:
            return f"Job title max is {JOB_MAX} characters."
        self.cast.pin(plat or default_platform, user, job, set_by=set_by)
        where = plat or default_platform
        return f"Pinned {where}:{user} as {job}"

    # ── Credits list: everyone in the roll, with a tick box (admin On stream → Credits list) ──

    def roles(self, c: Chatter) -> list[str]:
        """What a chatter is in the credits: mod / vip / sub / paid, then raider / follower /
        gifted / donor from this session's alerts."""
        out = [r for r, on in (("mod", c.is_mod), ("vip", c.is_vip), ("sub", c.is_subscriber),
                               ("paid", c.is_paid)) if on]
        key = c.key.lower()
        for bucket, role in (("raiders", "raider"), ("followers", "follower"),
                             ("gifted", "gifted"), ("donors", "donor")):
            if key in self.cast.tags.get(bucket, set()) and role not in out:
                out.append(role)
        return out

    def checklist(self, filters: Optional[dict[str, Any]] = None) -> list[dict]:
        """Chatters matching the Credits list filters, as dicts with ``roles`` and ``job``.

        filters: status open / done / all, platforms "a,b", role (one of :meth:`roles`),
        q (name or job), sort first_seen / last_seen / name / messages."""
        f = filters or {}
        status = str(f.get("status") or "all")
        plats = {p for p in str(f.get("platforms") or "").split(",") if p}
        role = str(f.get("role") or "").lower()
        q = str(f.get("q") or "").strip().lower().lstrip("@")
        rows: list[dict] = []
        for c in self.list_chatters(str(f.get("sort") or "first_seen")):
            if status == "open" and c.ticked or status == "done" and not c.ticked:
                continue
            if plats and c.platform not in plats:
                continue
            roles = self.roles(c)
            if role and role not in roles:
                continue
            pin = self.cast.find_override(c.platform, c.username)
            job = str((pin or {}).get("job") or "")
            if q and q not in c.username.lower() and q not in c.display_name.lower() and q not in job.lower():
                continue
            d = c.to_dict()
            d["key"] = c.key
            d["roles"] = roles
            d["job"] = job
            rows.append(d)
        return rows

    def unticked(self) -> int:
        """How many chatters are not ticked yet on the Credits list."""
        return sum(1 for c in self.chatters.values() if not c.ticked)

    def tick(self, keys: list[str], done: bool) -> int:
        """Tick (or untick) chatters by key ``platform:username``. Returns how many changed."""
        changed = 0
        for key in keys:
            c = self.chatters.get(str(key))
            if c and c.ticked != bool(done):
                c.ticked = bool(done)
                changed += 1
        if changed:
            self._dirty = True
        return changed

    def checklist_csv(self, filters: Optional[dict[str, Any]] = None) -> str:
        """The Credits list (with the same filters) as CSV text, formula-safe."""
        import io

        from core.csv_safe import SafeWriter

        buf = io.StringIO()
        writer = SafeWriter(buf)
        writer.writerow(["ticked", "platform", "username", "display_name", "messages",
                         "first_seen", "last_seen", "roles", "job"])
        stamp = lambda ts: time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts)) if ts else ""
        for r in self.checklist(filters):
            writer.writerow([int(r["ticked"]), r["platform"], r["username"], r["display_name"],
                             r["messages"], stamp(r["first_seen"]), stamp(r["last_seen"]),
                             " ".join(r["roles"]), r["job"]])
        return buf.getvalue()

    def roster_csv(self) -> str:
        """Unique chatters as CSV (same columns as standalone Chat Credits)."""
        import io

        from core.csv_safe import SafeWriter

        buf = io.StringIO()
        writer = SafeWriter(buf)
        writer.writerow(["platform", "username", "display_name", "messages", "first_seen", "mod"])
        for c in self.list_chatters(self.theme.get("sort") or "first_seen"):
            writer.writerow([
                c.platform,
                c.username,
                c.display_name,
                c.messages,
                time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(c.first_seen)),
                int(bool(c.is_mod)),
            ])
        return buf.getvalue()
