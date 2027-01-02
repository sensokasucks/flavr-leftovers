"""Stream Core audit (2026-11-20, /mnt/project-files/ponytail-audit/STREAM_CORE_AUDIT.md) findings fixed in the
round of 2027-01-02. The others have their tests next to the code they touch:

  * #3 Kick chat lines on both chatroom channels count once -> tests/test_platform_events.py
  * #5 merging two viewers keeps their stream attendance -> tests/test_busy_chat.py
  * #6 the command tester keeps its pretend admin right until the command has run (here)
  * #7 chatter picture redirects are checked hop by hop -> tests/test_avatar_store.py
  * (helper scan 2026-12-17) stop() goes on past a failing step and closes the game plugins (here)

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


class StopTests(unittest.TestCase):
    def test_one_failing_step_does_not_skip_the_rest(self):
        """StreamCore.stop: the Discord bot's stop fails and a loop had died, yet the chat writer still saves and
        the game plugins (with their own databases) are still stopped."""
        from unittest import mock

        async def died():
            raise RuntimeError("loop crashed earlier")

        async def scenario():
            dead = asyncio.ensure_future(died())
            await asyncio.sleep(0)
            fake = mock.MagicMock()
            fake._end_task = main.StreamCore._end_task
            fake._stop_step = main.StreamCore._stop_step
            fake._stop = asyncio.Event()
            fake._metrics_task = dead
            fake._chat_trim_task = fake._games_task = fake._highlight_task = None
            fake._promo_task = fake._config_watch_task = fake._credits_task = None
            fake._game_workers = {}
            fake.adapters = {}
            fake.games = {}
            fake.chat_games.close_for_stop = mock.AsyncMock()
            fake.tts.refund_waiting = mock.AsyncMock()
            fake.discord.stop = mock.AsyncMock(side_effect=RuntimeError("Discord said no"))
            fake.companion.stop = mock.AsyncMock()
            fake.store.stop_writer = mock.AsyncMock()
            fake.plugins.stop_all = mock.AsyncMock()
            with mock.patch.object(main.log, "exception"):       # the two failures are logged, not shown here
                await main.StreamCore.stop(fake)
            fake.store.stop_writer.assert_awaited_once()
            fake.plugins.stop_all.assert_awaited_once()
            fake.companion.stop.assert_awaited_once()
        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
