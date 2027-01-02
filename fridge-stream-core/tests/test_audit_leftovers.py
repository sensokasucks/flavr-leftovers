"""Stream Core audit (2026-11-20, /mnt/project-files/ponytail-audit/STREAM_CORE_AUDIT.md) findings fixed in the
round of 2027-01-02. The others have their tests next to the code they touch:

  * #3 Kick chat lines on both chatroom channels count once -> tests/test_platform_events.py
  * #5 merging two viewers keeps their stream attendance -> tests/test_busy_chat.py
  * #6 the command tester keeps its pretend admin right until the command has run (here)
  * #7 chatter picture redirects are checked hop by hop -> tests/test_avatar_store.py

    python -m pytest tests/test_audit_leftovers.py -q
"""

from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import main  # noqa: E402
from core.permissions import PermissionManager  # noqa: E402


class CommandTesterTests(unittest.TestCase):
    def test_a_core_command_still_sees_the_pretend_admin(self):
        """Audit #6: credit_set checks PermissionLevel.ADMIN again inside the core handler; the tester's temporary
        admin right used to be taken away before that, so the test said "no permission"."""
        seen = []
        perms = PermissionManager({})

        async def core_command(event, req, cmd_def):
            seen.append(f"kick:{event.user.id}".lower() in perms.admins)

        router = SimpleNamespace(
            prefix="!", parse_message=lambda e: True,
            try_execute=lambda e: (SimpleNamespace(command_name="credit", args=[], qty=1, template="",
                                                   special="credit_set"), None),
            find=lambda name: SimpleNamespace(handler="core", group="core", permission=SimpleNamespace(value="admin")))
        fake = SimpleNamespace(perms=perms, router=router, games={}, _handle_core_command=core_command)
        out = asyncio.run(main.StreamCore.test_command(fake, "!credit Mod Moss", dry_run=False))
        self.assertTrue(out["ok"])
        self.assertEqual(seen, [True])                 # admin while the command ran
        self.assertEqual(perms.admins, set())          # and gone afterwards


if __name__ == "__main__":
    unittest.main()
