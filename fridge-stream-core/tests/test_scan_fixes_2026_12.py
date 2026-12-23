"""Fixes from the helper scan of 2026-12-17 (Claude Doc "Fix plan and scan of the bots, Stream Core
and the rest", Stream Core rows):

  * Ctrl+C on Windows runs the shutdown (main.install_stop_signals) and the shutdown refunds open
    bets, duels, a forming heist and paid !tts lines (ChatGames.close_for_stop, TtsEngine.refund_waiting)
  * the dashboard sign-in link holds no token (main.dashboard_link -> /admin/#signin)
  * GET /api/admin/config sends no saved secret, PUT keeps them (core/config_secrets.py)
  * a duel accepted while it expires no longer creates points (wagers.Duel.accept)
  * a slow game bridge no longer holds up chat (StreamCore._on_execute queues per game)
  * Kick / YouTube sign-in files are written with write-then-swap (core/safe_write.py)

    python -m pytest tests/test_scan_fixes_2026_12.py -q
"""

from __future__ import annotations

import asyncio
import copy
import os
import signal
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import main  # noqa: E402
from api import admin_routes  # noqa: E402
from api.server import CoreState  # noqa: E402
from core import config_secrets  # noqa: E402
from core.config import DEFAULTS, _deep_merge  # noqa: E402
from core.models import ExecuteRequest, Platform  # noqa: E402

from tests.test_chat_games import Base as GamesBase  # noqa: E402

TOKEN = "tok-123456789abc"


# ---------------------------------------------------------------- shutdown on Windows

class StopSignalTests(unittest.TestCase):
    def test_windows_ctrl_c_sets_the_stop_event(self):
        """Without add_signal_handler (Windows) Ctrl+C must still reach _run's shutdown."""
        if not hasattr(os, "kill") or os.name == "nt":
            self.skipTest("sends a real SIGINT to this process")
        old = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM)}
        self.addCleanup(lambda: [signal.signal(s, h) for s, h in old.items()])

        async def go():
            loop = asyncio.get_running_loop()
            stop = asyncio.Event()
            with mock.patch.object(loop, "add_signal_handler", side_effect=NotImplementedError):
                self.assertEqual(main.install_stop_signals(loop, stop), "signal")
            os.kill(os.getpid(), signal.SIGINT)
            await asyncio.wait_for(stop.wait(), timeout=2)
            # the second Ctrl+C is Python's own again (KeyboardInterrupt) for a hung shutdown
            self.assertIs(signal.getsignal(signal.SIGINT), signal.default_int_handler)

        asyncio.run(go())

    def test_other_systems_use_the_loop(self):
        async def go():
            loop = asyncio.get_running_loop()
            got = main.install_stop_signals(loop, asyncio.Event())
            for s in (signal.SIGINT, signal.SIGTERM):
                loop.remove_signal_handler(s)
            return got

        if os.name == "nt":
            self.skipTest("Windows has no loop signal handlers")
        self.assertEqual(asyncio.run(go()), "loop")


# ---------------------------------------------------------------- refunds on stop

class RefundOnStopTests(GamesBase):
    def test_open_prediction_duel_and_heist_are_refunded(self):
        async def go():
            for n in "abcdef":
                await self.points(n, 100)
            await self.g.predict.open("Q", ["x", "y"])
            await self.say("a", "!predict x 40")
            await self.say("b", "!duel @c 30")
            await self.say("d", "!heist 20")
            await self.say("e", "!join 20")
            self.assertEqual([await self.bal(n) for n in "abde"], [60, 70, 80, 80])
            back = await self.g.close_for_stop()
            self.assertEqual(back, 40 + 30 + 20 + 20)
            self.assertEqual([await self.bal(n) for n in "abcdef"], [100] * 6)
            self.assertIsNone(self.g.predict.p)
            self.assertEqual(self.g.duel.pending, {})
            self.assertIsNone(self.g.heist.h)
            # nothing left: a second call gives nothing back twice
            self.assertEqual(await self.g.close_for_stop(), 0)
        asyncio.run(go())

    def test_decided_heist_still_pays_its_haul(self):
        async def go():
            for n in "ab":
                await self.points(n, 100)
            await self.say("a", "!heist 50")
            await self.say("b", "!join 50")
            await self.tick(61)                  # decided; the story waits on timers
            self.assertTrue(self.g.heist.running)
            await self.g.close_for_stop()        # runs the story timers now
            self.assertFalse(self.g.heist.running)
            self.assertEqual(self.g._jobs, [])
        asyncio.run(go())


class TtsRefundOnStopTests(unittest.TestCase):
    def test_waiting_paid_lines_are_refunded(self):
        from tests import test_tts

        t = test_tts.Base("run")
        t.setUp()
        self.addCleanup(t.doCleanups)
        run = test_tts.run
        uid = run(t.store.get_or_create_user("twitch", "u-nova", "nova", "Nova"))
        run(t.store.adjust_points(uid, 150))
        self.assertEqual(run(t.engine.handle_command(test_tts.chat("!tts hello there"))), (True, ""))
        self.assertEqual(run(t.store.get_user(uid))["points"], 50)
        self.assertEqual(run(t.engine.refund_waiting()), 1)
        self.assertEqual(run(t.store.get_user(uid))["points"], 150)
        self.assertEqual(len(t.engine.pending), 0)


# ---------------------------------------------------------------- duel race

class DuelRaceTests(GamesBase):
    def test_accept_while_expiring_creates_no_points(self):
        async def go():
            await self.points("a", 100)
            b_uid = await self.points("b", 100)
            await self.say("a", "!duel @b 40")
            real_spend = self.g.spend

            async def spend_then_expire(uid, amount, reason):
                got = await real_spend(uid, amount, reason)
                if uid == b_uid and reason == "duel stake":
                    await self.tick(61)          # the duel runs out while b's stake is taken
                return got

            self.g.spend = spend_then_expire
            await self.say("b", "!accept")
            self.assertEqual(await self.bal("a") + await self.bal("b"), 200)
            self.assertEqual([await self.bal("a"), await self.bal("b")], [100, 100])
            self.assertIn("too late", self.replies[-1])
        asyncio.run(go())


# ---------------------------------------------------------------- sign-in link

class SignInLinkTests(unittest.TestCase):
    def test_link_holds_no_token(self):
        self.assertEqual(main.dashboard_link("0.0.0.0", 3850), "http://127.0.0.1:3850/admin/#signin")
        js = (ROOT / "admin" / "admin.js").read_text(encoding="utf-8")
        self.assertIn('location.origin + "/admin/#signin"', js)        # Copy sign-in link
        self.assertNotIn('"/admin/#token=" + encodeURIComponent', js)
        self.assertIn("if (signInFromLink) signInHere();", js)


# ---------------------------------------------------------------- secrets

LIVE_SECRETS = {
    "points": {"admin_token": TOKEN},
    "kick": {"client_secret": "kick-secret-123", "pusher_key": "public-pusher"},
    "twitch": {"client_secret": ""},
    "youtube": {"api_key": "AIza-123456", "client_secret": "g-secret-123"},
    "discord": {"token": "discord-bot-token-123"},
    "tts": {"server": {"api_key": "tts-key-123"}},
    "minecraft": {"rcon_password": "rcon-pass-123", "enabled": False},
}


class ConfigSecretsTests(unittest.TestCase):
    def test_hide_blanks_secrets_and_lists_saved_ones(self):
        cfg = _deep_merge(DEFAULTS, LIVE_SECRETS)
        shown, saved = config_secrets.hide_secrets(cfg)
        self.assertEqual(saved, ["discord.token", "kick.client_secret", "minecraft.rcon_password",
                                 "tts.server.api_key", "youtube.api_key", "youtube.client_secret"])
        text = repr(shown)
        for secret in ("kick-secret-123", "AIza-123456", "g-secret-123", "discord-bot-token-123",
                       "tts-key-123", "rcon-pass-123"):
            self.assertNotIn(secret, text)
        self.assertEqual(shown["kick"]["pusher_key"], "public-pusher")   # not a secret
        self.assertEqual(shown["points"]["admin_token"], TOKEN)          # the page holds it anyway
        self.assertEqual(cfg["kick"]["client_secret"], "kick-secret-123")  # live copy untouched

    def test_keep_and_clear(self):
        live = _deep_merge(DEFAULTS, LIVE_SECRETS)
        form, _ = config_secrets.hide_secrets(live)
        form["youtube"]["api_key"] = "AIza-new"
        form["tts"].pop("server")
        config_secrets.keep_secrets(form, live, ["kick.client_secret", "not.a.secret"])
        self.assertEqual(form["youtube"]["api_key"], "AIza-new")          # typed: replaced
        self.assertEqual(form["youtube"]["client_secret"], "g-secret-123")  # blank: kept
        self.assertEqual(form["discord"]["token"], "discord-bot-token-123")
        self.assertEqual(form["tts"]["server"]["api_key"], "tts-key-123")  # missing: kept
        self.assertEqual(form["kick"]["client_secret"], "")                # ticked Remove

    def test_routes(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        state = CoreState()
        state.config = _deep_merge(DEFAULTS, LIVE_SECRETS)
        saved = {}

        def fake_save(cfg):
            saved.clear()
            saved.update(copy.deepcopy(cfg))
            return Path("config.yaml")

        app = FastAPI()
        app.include_router(admin_routes.create_admin_router(state))
        client = TestClient(app)
        head = {"X-Admin-Token": TOKEN}
        with mock.patch.object(admin_routes, "save_config", side_effect=fake_save), \
                mock.patch.object(admin_routes, "load_config", side_effect=lambda: copy.deepcopy(saved)):
            got = client.get("/api/admin/config", headers=head)
            self.assertEqual(got.status_code, 200, got.text)
            body = got.json()
            self.assertNotIn("discord-bot-token-123", got.text)
            self.assertIn("discord.token", body["secrets_set"])
            # the form sends back what it got (blank secrets) and ticks one Remove box
            res = client.put("/api/admin/config", headers=head,
                             json={"config": body["config"], "clear_secrets": ["youtube.api_key"]})
            self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(saved["discord"]["token"], "discord-bot-token-123")
        self.assertEqual(saved["kick"]["client_secret"], "kick-secret-123")
        self.assertEqual(saved["youtube"]["api_key"], "")


# ---------------------------------------------------------------- slow bridge

class SlowGame:
    """A game whose bridge takes ``delay`` seconds per command."""

    def __init__(self, delay):
        self.delay = delay
        self.done = []

    async def execute(self, req):
        await asyncio.sleep(self.delay)
        self.done.append(req.command_name)
        return {"success": True}

    async def stop(self):
        pass


class GameQueueTests(unittest.TestCase):
    def test_chat_does_not_wait_for_the_bridge(self):
        async def go():
            core = main.StreamCore.__new__(main.StreamCore)   # just what _on_execute needs
            game = SlowGame(0.2)
            core.games = {"slowgame": game}
            core.router = mock.Mock(find=lambda name: mock.Mock(group="slowgame"))
            core.metrics = mock.Mock()
            core.bus = mock.Mock()
            t0 = time.monotonic()
            for name in ("one", "two", "three"):
                await core._on_execute(ExecuteRequest(command_name=name, template=name, args=[], platform=Platform.KICK))
            self.assertLess(time.monotonic() - t0, 0.1)        # chat went straight on
            await asyncio.wait_for(core._game_queues["slowgame"].join(), timeout=3)
            self.assertEqual(game.done, ["one", "two", "three"])  # in order, one at a time
            for task in core._game_workers.values():
                task.cancel()

        asyncio.run(go())


# ---------------------------------------------------------------- sign-in token files

class TokenFileTests(unittest.TestCase):
    def test_kick_and_youtube_use_write_then_swap(self):
        from adapters import kick_auth, youtube_auth

        for mod, cls in ((kick_auth, kick_auth.KickAuth), (youtube_auth, youtube_auth.YouTubeAuth)):
            with tempfile.TemporaryDirectory() as tmp:
                auth = cls()
                auth._path = Path(tmp) / "token.json"
                auth._tok = {"access_token": "abc"}
                with mock.patch.object(mod, "write_text_atomic", wraps=mod.write_text_atomic) as w:
                    auth._save()
                w.assert_called_once()
                self.assertIn("abc", auth._path.read_text(encoding="utf-8"))
                self.assertFalse((Path(tmp) / "token.json.tmp").exists())


if __name__ == "__main__":
    unittest.main()
