"""
Configuration loader and saver.

Supports YAML or JSON. Looks for config.yaml / config.json next to
the working directory or under ./config/.

The GUI config editor (admin dashboard) uses the same paths so tech
users and non-tech users share one source of truth.
"""

from __future__ import annotations

import copy
import json
import logging
import shutil
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import yaml

from core import plugin_manifest as _plugin_manifest
from core.credits_theme import LOOK_DEFAULTS
from core.safe_write import write_text_atomic

from core.reactions import DEFAULT_REACTIONS as _REACTIONS_DEFAULTS

log = logging.getLogger("core.config")

# Project root = parent of core/
ROOT = Path(__file__).resolve().parent.parent


class ConfigError(RuntimeError):
    """Invalid or unreadable config file."""


# Every setting Core knows, with its default. ``load_config`` lays the user's file on top
# (deep merge), so a key missing from config.yaml gets the value here. New settings go here
# first; the dashboard's Config page and config/config.example.yaml should match.
DEFAULTS: Dict[str, Any] = {
    "core": {
        "host": "127.0.0.1",
        "port": 3850,
        "command_prefix": "!",
        "log_level": "INFO",
        # write a cleaned log file each run to data/logs_to_share, safe to send to a helper
        # (core/debug_log.py; dashboard Setup > Core > Advanced, "Log files for troubleshooting")
        "log_files": True,
        # open the admin dashboard (signed in) in the browser each time Core starts
        "open_dashboard": False,
    },
    "kick": {
        "enabled": False,  # opt-in chat platform
        "channel_slug": "YOUR_KICK_CHANNEL",
        "poll_viewer_interval_sec": 15,
        # look up each chatter's profile picture once (cached in data/kick_avatars.json)
        "avatars": True,
        # the streamer's own Kick app (kick.com/settings/developer) for "Connect Kick", which
        # lets Core post into Kick chat (adapters/kick_auth.py). Reading chat never needs it.
        "client_id": "",
        "client_secret": "",
    },
    "twitch": {
        "enabled": False,  # opt-in chat platform
        "channel": "YOUR_TWITCH_CHANNEL",
        # BetterTTV / FrankerFaceZ / 7TV emotes in the chat payload + chat overlay
        "third_party_emotes": True,
        # chatter profile pictures through the Twitch API (needs "Connect Twitch" in the dashboard;
        # cached in data/twitch_avatars.json)
        "avatars": True,
        # bits power-ups with their bits, on-screen celebrations, charity donations and Hype
        # Train summaries through Twitch EventSub (needs "Connect Twitch" as the channel owner)
        "paid_events": True,
        # Advanced: your own Twitch app instead of Stream Core's built-in public one.
        # Empty = built-in. A secret only exists for a "Confidential" app; keep it out of git.
        "client_id": "",
        "client_secret": "",
    },
    "youtube": {
        "enabled": False,  # opt-in chat platform
        # mode: "innertube" (no key/quota) | "official" (Data API v3)
        # auto = official if api_key set, else innertube
        "mode": "innertube",
        "api_key": "",
        "channel_id": "",
        "video_id": "",
        "live_chat_id": "",
        # How often to ask YouTube for new chat, in seconds. 0 = what YouTube suggests
        # (usually a few seconds). Official mode never goes faster than YouTube asks.
        "poll_interval_sec": 0,
        # the streamer's own Google OAuth client ("TVs and Limited Input devices") for
        # "Connect YouTube", which lets Core post replies into the live chat
        # (adapters/youtube_auth.py, docs/YOUTUBE_APP_SETUP.md). Reading chat never needs it.
        "client_id": "",
        "client_secret": "",
    },
    # Where Core's replies (command answers, game and chat game lines) go, per platform
    # (main.py CoreApp._reply_mode; dashboard: Settings → Core + chat platforms):
    #   auto    = into the platform's real chat when Core is signed in to post there
    #             (Connect Kick / Connect Twitch / Connect YouTube), else on the overlay
    #   chat    = into the real chat only (nothing on the overlay, even if posting fails)
    #   overlay = only on the overlay / Stream Rooms reply screen (never posts)
    #   both    = into the real chat and on the overlay
    "replies": {
        "kick": "auto",
        "twitch": "auto",
        "youtube": "auto",
    },
    # Chat smoothing (core/chat_pacer.py): let a platform's chat out at an even pace instead
    # of in clumps. Off by default; max_delay_sec caps how long any line is held.
    "chat_smoothing": {
        "kick": False,
        "twitch": False,
        "youtube": False,
        "max_delay_sec": 5,
    },
    "permissions": {
        "admin": ["YOUR_USERNAME"],
        "mod": [],
    },
    "metrics": {
        "messageWindowSec": 60,
        "commandWindowSec": 120,
        "viewerWeight": 0.4,
        "cpmWeight": 0.3,
        "commandWeight": 0.3,
        "maxViewersForFull": 500,
        "maxCpmForFull": 30,
        "maxCommandsForFull": 10,
    },
    # Chatter profile pictures, saved by Core for every overlay and Stream Rooms
    # (core/avatar_store.py, files in data/avatars/, served at /avatars/...)
    "avatars": {
        "save_local": True,   # download each picture once and serve it from Core
        "hide": [],           # names whose picture is never shown ("kick:name" = one platform)
    },
    "overlay": {
        "show_inventory_seconds": 12,
        "alert_duration_ms": 6000,
        # Metrics overlay (/overlay/overlay.html) modules. All on by default.
        # Query string still wins: ?show=health,power or ?hide=food,armor
        "modules": {
            "health": True,
            "food": True,
            "xp": True,
            "deaths": True,
            "armor": True,
            "viewers": True,
            "cpm": True,
            "power": True,
            "effects": True,
            "inventory": True,
        },
        "replies_enabled": False,
    },
    "points": {
        "enabled": False,
        "per_message": 1,
        "cooldown_sec": 30,
        "sub_points": 500,       # per sub / resub (live platform events only)
        "follow_points": 250,    # once per viewer
        "gift_points": 1000,     # to the gifter, per sub gifted
        "jewels_points": 0,      # per YouTube gift bought with Jewels (0 = none)
        "admin_token": "change-me",
    },
    "chat_log": {
        "enabled": False,  # persist messages to SQLite (Chat History tab)
        "only_flagged": False,  # save only red-flagged chatters' lines (red_flags)
        "keep_days": 0,  # trim lines older than this (0 = forever; red-flagged chatters' lines kept)
    },
    # Red flags (core/red_flags.py, People → Red flags page): a chat line with one of these
    # phrases puts its sender on a list kept off every overlay and out of Stream Rooms
    "red_flags": {
        "enabled": True,     # off = nobody hidden, nobody new flagged (the list is kept)
        "skip_mods": True,   # moderators and the streamer never get flagged by a phrase
        "phrases": [],       # case-insensitive whole words; * = any letters ("scam*")
        # your own flags, each with its own phrases and actions (core/chat_flags.py)
        "custom": [],
    },
    "credits": {
        "enabled": False,  # unique-chatter end credits overlay
        "ignore_own_channel": True,
        "min_message_length": 1,
        "ignore_usernames": [
            "nightbot",
            "streamelements",
            "streamlabs",
            "moobot",
            "fossabot",
            "wizebot",
            "sery_bot",
            "commanderroot",
            "soundalerts",
        ],
        "title": "Thanks for watching",
        "subtitle": "",
        "footer": "See you next stream",
        "section_label": "Chatters",
        "group_by_platform": False,
        "sort": "first_seen",
        "columns": 2,
        "speed_px_per_sec": 42,
        "gap_after_loop_sec": 2.5,
        "mode": "loop",
        "show_platform": True,
        "show_message_count": False,
        "highlight_mods": True,
        "style_id": "names",
        "command_permission": "mod",
        "font_family": '"Palatino Linotype", Palatino, "Times New Roman", Georgia, serif',
        "title_size_px": 54,
        "name_size_px": 22,
        "title_color": "#f3e2b0",
        "name_color": "#f4f0e6",
        "muted_color": "#9a8f78",
        "mod_color": "#e8c36a",
        "background": "transparent",
        "text_shadow": "0 2px 8px rgba(0,0,0,0.85)",
        "letter_spacing_em": 0.04,
        "column_gap_px": 48,
        "row_gap_px": 10,
        "max_width_px": 920,
        "custom_font_url": "",
    },
    # Same entries as core/command_groups.py DEFAULT_GROUPS; keep the two in sync.
    "command_groups": {
        "core": {
            "enabled": True,
            "always": True,
            "bind": None,
            "description": "Built-in Core commands (!help, !permit)",
        },
        "points": {
            "enabled": True,
            "always": False,
            "bind": "points",
            "description": "Chat points (!points / !balance)",
        },
        "credits": {
            "enabled": True,
            "always": False,
            "bind": "credits",
            "description": "End credits (!credit / !credits)",
        },
        "reactions": {
            "enabled": True,
            "always": False,
            "bind": "reactions",
            "description": "Chat reactions (emoji / !tomato → Stream Rooms or fallback overlay)",
        },
        "chat_games": {
            "enabled": True,
            "always": False,
            "bind": "chat_games",
            "description": "Chat games + crowd moments (combos, hype, polls, predictions, slots, heists …)",
        },
    },
}
DEFAULTS["credits"].update(LOOK_DEFAULTS)
# Chat reactions block (Admin → Config → Reactions). Built from core/reactions.py.
DEFAULTS["reactions"] = copy.deepcopy(_REACTIONS_DEFAULTS)
# Chat games (Admin → Chat games). Off by default; core/chat_games/config.py fills the rest.
DEFAULTS["chat_games"] = {"enabled": False}
# Highlighted message overlay (core/highlights.py DEFAULTS; Chat box page -> Highlighted message)
# read_aloud is also written by the Read aloud (TTS) page (tts.triggers.highlight.enabled)
DEFAULTS["highlight"] = {"hold_sec": 0, "show_avatar": True, "read_aloud": False}
# Text-to-speech (core/tts.py DEFAULTS; Setup → Read aloud (TTS)). Off until switched on.
from core.tts import DEFAULTS as _TTS_DEFAULTS  # noqa: E402
DEFAULTS["tts"] = copy.deepcopy(_TTS_DEFAULTS)
# Discord bot + video requests (core/discord_bot.py, core/video_requests.py; Setup → Discord &
# video requests). Both off until switched on; the bot token stays in this file only.
from core.discord_bot import DEFAULTS as _DISCORD_DEFAULTS  # noqa: E402
from core.video_requests import DEFAULTS as _VR_DEFAULTS  # noqa: E402
DEFAULTS["discord"] = copy.deepcopy(_DISCORD_DEFAULTS)
DEFAULTS["video_requests"] = copy.deepcopy(_VR_DEFAULTS)
# Merch & sponsors (core/promos.py DEFAULTS; Setup → Chat & viewers → Merch & sponsors). Off
# until switched on; the promo list itself is "items" (saved by api/promo_routes.py).
from core.promos import DEFAULTS as _PROMO_DEFAULTS  # noqa: E402
DEFAULTS["promos"] = copy.deepcopy(_PROMO_DEFAULTS)
# Phone remote (core/phone_remote.py DEFAULTS; Setup → Phone remote). Off until switched on.
DEFAULTS["phone_remote"] = {"enabled": False, "stop_on_exit": True, "host": ""}

# Game plugins (plugins/<id>/plugin.json) add their own section, switched off, and command group.
_plugin_manifest.set_reserved_ids(DEFAULTS)
for _pid, _section in _plugin_manifest.config_defaults().items():
    DEFAULTS[_pid] = _section
for _pid, _group in _plugin_manifest.group_defaults().items():
    DEFAULTS["command_groups"].setdefault(_pid, _group)


def _deep_merge(base: dict, override: dict) -> dict:
    """Return ``base`` with ``override`` laid on top; nested dicts are merged key by key, not replaced.

    Neither input is changed (nested dicts that are not merged are shared, not copied).
    """
    result = dict(base)
    for k, v in override.items():
        if k in result and isinstance(result[k], dict) and isinstance(v, dict):
            result[k] = _deep_merge(result[k], v)
        else:
            result[k] = v
    return result


def sanitize_yaml_text(text: str) -> Tuple[str, bool]:
    """
    YAML forbids tab characters as indentation. Windows editors (and an
    earlier example file) sometimes sneak a tab in, which crashes PyYAML
    with ScannerError on the next key.

    - Strip a UTF-8 BOM if present.
    - If a known top-level section is tab-indented, unindent it (the
      GitHub example had a tab before `overlay:`).
    - Any other tabs become spaces (tab stops of 2).
    """
    changed = False
    if text.startswith("\ufeff"):
        text = text.lstrip("\ufeff")
        changed = True
    if "\t" not in text:
        return text, changed

    top = set(DEFAULTS)
    lines: list[str] = []
    for raw in text.splitlines(True):
        if "\t" not in raw:
            lines.append(raw)
            continue
        changed = True
        newline = "\n" if raw.endswith("\n") else ""
        body = raw[:-1] if newline else raw
        if body.endswith("\r"):
            body = body[:-1]
        stripped = body.lstrip(" \t")
        lead = body[: len(body) - len(stripped)]
        key = stripped.split(":", 1)[0].strip()
        is_section = bool(stripped) and not stripped.startswith("#") and key in top
        if is_section and "\t" in lead:
            lines.append(stripped + newline)
        else:
            lines.append(lead.expandtabs(2) + stripped + newline)
    return "".join(lines), True


def _read_text(path: Path) -> str:
    """Read a config / commands file as text."""
    # utf-8-sig strips a Windows/Notepad BOM if one is present
    return path.read_text(encoding="utf-8-sig")


def _parse_yaml(text: str, source: Path | str) -> dict:
    """Parse YAML text into a dict, raising ConfigError with a plain-language fix when it is broken."""
    cleaned, _ = sanitize_yaml_text(text)
    try:
        data = yaml.safe_load(cleaned) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(
            f"Could not parse {source}. YAML does not allow tab characters "
            f"for indentation.\nDetails: {exc}\n"
            "Fix: copy config/config.example.yaml over config/config.yaml "
            "(or replace tabs with spaces) and try again."
        ) from exc
    if data and not isinstance(data, dict):
        raise ConfigError(f"{source} must be a YAML mapping (key: value), not {type(data).__name__}")
    return data if isinstance(data, dict) else {}


def resolve_config_path(path: Path | str | None = None) -> Optional[Path]:
    """Return the first existing config file path, or None."""
    candidates = []
    if path:
        candidates.append(Path(path))
    candidates.extend(
        [
            Path("config.yaml"),
            Path("config.yml"),
            Path("config.json"),
            Path("config/config.yaml"),
            Path("config/config.yml"),
            Path("config/config.json"),
            ROOT / "config" / "config.yaml",
            ROOT / "config" / "config.yml",
            ROOT / "config" / "config.json",
        ]
    )
    for p in candidates:
        if p.exists():
            return p.resolve()
    return None


def default_config_write_path() -> Path:
    """Preferred path when creating / overwriting config.yaml."""
    preferred = ROOT / "config" / "config.yaml"
    preferred.parent.mkdir(parents=True, exist_ok=True)
    return preferred


def ensure_seed_files() -> None:
    """
    First-run: copy example config/commands into place and create data/.

    Safe to call on every start. Never overwrites an existing config.yaml.
    Also rewrites the example file if it still contains tabs (old clones).
    """
    cfg_dir = ROOT / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (ROOT / "data").mkdir(parents=True, exist_ok=True)

    example = cfg_dir / "config.example.yaml"
    target = cfg_dir / "config.yaml"
    if example.exists():
        ex_text = _read_text(example)
        cleaned, changed = sanitize_yaml_text(ex_text)
        if changed:
            try:
                example.write_text(cleaned, encoding="utf-8")
                log.warning("Removed tab indentation from %s", example)
            except OSError:
                log.warning("Could not rewrite tab characters in %s", example)
        else:
            cleaned = ex_text
        if not target.exists():
            target.write_text(cleaned, encoding="utf-8")
            log.info("Created %s from config.example.yaml (platforms off)", target)

    cmd_example = cfg_dir / "commands.example.json"
    cmd_target = cfg_dir / "commands.json"
    if not cmd_target.exists() and cmd_example.exists():
        shutil.copyfile(cmd_example, cmd_target)
        log.info("Created %s from commands.example.json", cmd_target)


def load_config(path: Path | str | None = None) -> dict:
    """Read the config file (creating it from the example on first run) merged over DEFAULTS.

    Tabs in a YAML file are fixed on disk first. Called at start by main.py, after admin
    saves, before Core writes the file itself, and when the file watcher sees a hand edit.
    """
    ensure_seed_files()
    data: dict = {}
    found = resolve_config_path(path)
    if found:
        text = _read_text(found)
        if found.suffix in (".yaml", ".yml"):
            cleaned, changed = sanitize_yaml_text(text)
            if changed:
                try:
                    found.write_text(cleaned, encoding="utf-8")
                    log.warning(
                        "Rewrote %s to replace tab indentation (YAML forbids tabs)",
                        found,
                    )
                except OSError:
                    log.warning(
                        "Config %s contains tabs; loaded after converting to spaces",
                        found,
                    )
                text = cleaned
            data = _parse_yaml(text, found)
        else:
            try:
                data = json.loads(text)
            except json.JSONDecodeError as exc:
                raise ConfigError(f"Could not parse {found}: {exc}") from exc
            if not isinstance(data, dict):
                data = {}
        log.info("Loaded config from %s", found)
    else:
        log.warning("No config file found – using defaults. Copy config.example.yaml")

    return _deep_merge(DEFAULTS, apply_moved_sections(data))


def apply_moved_sections(data: dict) -> dict:
    """A plugin that took over one of Core's sections under its own id ("config_moved_from")
    keeps the user's old settings: whatever its own section doesn't set yet comes from the old
    block (so a hand-written "stonks: enabled: true" still gets the old market settings). The
    old block stays in the file (harmless), so going back to an older Core loses nothing."""
    moves = _plugin_manifest.moved_sections()
    if not moves or not isinstance(data, dict):
        return data
    out = dict(data)
    for old, pid in moves.items():
        if not isinstance(out.get(old), dict):
            continue
        mine = out.get(pid) if isinstance(out.get(pid), dict) else {}
        merged = _deep_merge(copy.deepcopy(out[old]), mine)
        if merged != mine:
            out[pid] = merged
            log.info("Settings for plugin %s filled in from the old %s: section", pid, old)
    return out


def save_config(data: dict, path: Path | str | None = None) -> Path:
    """
    Write config as clean YAML (no comments). Merges with DEFAULTS keys
    so the on-disk file stays complete and readable.

    Returns the path written.
    """
    # This writes exactly ``data`` (plus DEFAULTS for missing keys), so callers must pass the
    # whole config, not just one section: the admin routes start from the live config and
    # change their part, which is what keeps command_groups / plugin blocks from being dropped.
    if path:
        target = Path(path)
    else:
        existing = resolve_config_path()
        target = existing if existing and existing.suffix in (".yaml", ".yml") else default_config_write_path()

    # Keep only known top-level sections + any extra user keys
    merged = _deep_merge(DEFAULTS, data or {})

    # Prefer a stable key order matching DEFAULTS
    ordered: Dict[str, Any] = {}
    for key in DEFAULTS:
        if key in merged:
            ordered[key] = merged[key]
    for key, val in merged.items():
        if key not in ordered:
            ordered[key] = val

    target.parent.mkdir(parents=True, exist_ok=True)
    text = yaml.safe_dump(
        ordered,
        default_flow_style=False,
        allow_unicode=True,
        sort_keys=False,
        width=100,
        indent=2,
    )
    # Header so non-tech users know what the file is
    header = (
        "# Fridge Stream Core configuration\n"
        "# Edited by the admin Config UI or by hand.\n"
        "# Chat platform changes apply live; restart Stream Core for games and the port.\n\n"
    )
    # write-then-swap: a crash mid-save must not leave an empty config.yaml (every platform off)
    write_text_atomic(target, header + text)
    log.info("Saved config to %s", target)
    return target.resolve()


def resolve_commands_path() -> Path:
    """config/commands.json, or the example file while there is no commands.json yet."""
    p = ROOT / "config" / "commands.json"
    if p.exists():
        return p
    example = ROOT / "config" / "commands.example.json"
    if example.exists():
        return example
    return p


def load_commands(path: Path | str | None = None) -> dict:
    """The commands file as a dict ({} when missing or invalid; errors are logged, not raised)."""
    target = Path(path) if path else resolve_commands_path()
    if not target.exists():
        return {}
    try:
        data = json.loads(_read_text(target))
    except json.JSONDecodeError as exc:
        log.error("Invalid commands JSON in %s: %s", target, exc)
        return {}
    return data if isinstance(data, dict) else {}


def save_commands(data: dict, path: Path | str | None = None) -> Path:
    """Write commands.json (pretty-printed). Always targets config/commands.json."""
    if path:
        target = Path(path)
    else:
        target = ROOT / "config" / "commands.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data or {}, indent=2, ensure_ascii=False) + "\n"
    # write-then-swap: a crash mid-save must not empty commands.json (all command groups lost)
    write_text_atomic(target, text)
    log.info("Saved commands to %s", target)
    return target.resolve()


def config_file_info() -> Tuple[Optional[str], Optional[str]]:
    """Return (config_path, commands_path) as strings for the API."""
    cfg = resolve_config_path()
    cmd = resolve_commands_path()
    return (
        str(cfg) if cfg else str(default_config_write_path()),
        str(cmd),
    )
