"""
Write a text file so a crash can never leave it empty or cut off ("write-then-swap").

The text goes to ``<name>.tmp`` next to the file first, is flushed to disk, and only then replaces
the real file in one step (``os.replace``, atomic on Windows and Linux). A crash, forced restart or
power cut mid-save leaves either the old file or the new one, never half of one.

Used by (audit 2026-11-20, finding 4): ``core/config.py`` (``save_config`` -> config/config.yaml,
``save_commands`` -> config/commands.json), and the Twitch, Kick and YouTube sign-in token files
(``adapters/twitch_auth.py``, ``kick_auth.py``, ``youtube_auth.py``; the last two since the helper
scan of 2026-12-17). Thirteen older modules still do the same thing by hand with ``tmp.replace(path)``; they can
move to this helper later (audit finding 10), nothing else needs to change for that.
"""

from __future__ import annotations

import os
from pathlib import Path


def write_text_atomic(path: Path | str, text: str, encoding: str = "utf-8") -> None:
    """Replace ``path`` with ``text`` in one step. Creates the parent folder; raises OSError on failure
    (the old file is then left as it was, and a stray ``.tmp`` is removed when possible)."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    try:
        # Same line endings as Path.write_text (\n becomes \r\n on Windows), so files edited by hand
        # in Notepad look the same as before this helper.
        with open(tmp, "w", encoding=encoding) as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())  # on disk before the swap, so a power cut can't swap in an empty file
        os.replace(tmp, target)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
