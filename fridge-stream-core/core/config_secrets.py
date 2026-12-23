"""
Saved secrets in config.yaml never travel to the browser (helper scan 2026-12-17).

GET /api/admin/config (api/admin_routes.get_config) used to send the whole live config, so every
saved secret (the Discord bot token, Kick / Twitch / Google client secrets, the YouTube API key,
the TTS server key, a game plugin's password) reached any page holding the admin token, and its
screen. Now:

  * ``hide_secrets(config)`` gives the copy the dashboard gets: each secret field (see
    ``is_secret_key``) is "" and its dotted path is listed in ``secrets_set`` when a value is saved.
    The Settings form shows "Saved (hidden)" for those (admin.js fillConfigForm / markSavedSecret).
  * ``keep_secrets(incoming, live, clear)`` runs on PUT /api/admin/config before save_config: a
    secret field that comes back empty or missing keeps the saved value, so the form can send its
    blank boxes; ``clear`` (body field ``clear_secrets``, the "Remove the saved one" tick boxes)
    names the ones to really empty.

points.admin_token is left as it is: the page asking already holds that token, and the Points
form edits it with its own keep rule (api/admin_routes.keep_admin_token).
Keep the key rule in step with core/debug_log.SECRET_KEY_WORDS, which hides the same values in logs.
"""

from __future__ import annotations

import copy
import re
from typing import Any, Dict, Iterable, List, Tuple

# A key is secret when its last word is one of these: client_secret, token, api_key, password,
# rcon_password, key ... "pusher_key" (Kick's public chat key) and words like "hotkey" don't match.
_SECRET_KEY = re.compile(r"^(?:.*_)?(?:secret|token|password|passwd|api_?key|apikey)$|^key$", re.IGNORECASE)
# Never hidden: the dashboard's own password (see the module comment).
NOT_HIDDEN = {"points.admin_token"}


def is_secret_key(key: Any) -> bool:
    """True for a config key whose value is a secret (client_secret, token, api_key, key ...)."""
    return bool(_SECRET_KEY.match(str(key or "")))


def _secret_paths(node: Any, prefix: str = "") -> List[Tuple[str, Any]]:
    """(dotted path, value) of every secret string field in ``node``, at any depth (lists skipped:
    no secret lives in a list today)."""
    out: List[Tuple[str, Any]] = []
    if not isinstance(node, dict):
        return out
    for k, v in node.items():
        path = f"{prefix}.{k}" if prefix else str(k)
        if isinstance(v, dict):
            out.extend(_secret_paths(v, path))
        elif is_secret_key(k) and isinstance(v, str) and path not in NOT_HIDDEN:
            out.append((path, v))
    return out


def _set(node: Dict[str, Any], path: str, value: Any) -> None:
    """Set ``a.b.c`` in nested dicts, making the missing ones."""
    *parents, last = path.split(".")
    for p in parents:
        nxt = node.get(p)
        if not isinstance(nxt, dict):
            nxt = {}
            node[p] = nxt
        node = nxt
    node[last] = value


def _get(node: Any, path: str) -> Any:
    """``a.b.c`` from nested dicts, or None."""
    for p in path.split("."):
        if not isinstance(node, dict):
            return None
        node = node.get(p)
    return node


def hide_secrets(config: Dict[str, Any]) -> Tuple[Dict[str, Any], List[str]]:
    """(a copy of ``config`` with every secret blanked, sorted paths of the secrets that are saved).

    Called by GET /api/admin/config. The live config itself is never changed.
    """
    out = copy.deepcopy(config or {})
    saved: List[str] = []
    for path, value in _secret_paths(out):
        if value.strip():
            saved.append(path)
        _set(out, path, "")
    return out, sorted(saved)


def keep_secrets(incoming: Dict[str, Any], live: Dict[str, Any], clear: Iterable[str] = ()) -> List[str]:
    """Put saved secrets back into ``incoming`` where the form sent "" or nothing. Returns the
    paths that were kept.

    Called by PUT /api/admin/config before save_config. ``live`` is the running config (what is
    saved); ``clear`` is the body's ``clear_secrets``: those paths are saved as "" instead. A path
    in ``clear`` that is not a secret field is ignored.
    """
    clear_set = {str(c) for c in clear or ()}
    kept: List[str] = []
    for path, value in _secret_paths(live or {}):
        if not value.strip():
            continue
        if path in clear_set:
            _set(incoming, path, "")
            continue
        sent = _get(incoming, path)
        if sent is None or (isinstance(sent, str) and not sent.strip()):
            _set(incoming, path, value)
            kept.append(path)
    return kept
