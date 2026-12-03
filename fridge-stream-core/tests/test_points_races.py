"""Points that must not be lost or created when two things hit one viewer at once
(Ponytail audit 2026-11-20, findings 1, 2 and 4).

    python -m pytest tests/test_points_races.py -v

* Finding 1: a chat-point / payout award (``Store._award_in``) and a spend (``_spend_points_sync``)
  for the same viewer at the same moment. The award must hold the write lock before it reads.
* Finding 2: a heist ``!join`` or prediction bet whose stake is taken just as the join window ends
  or a mod settles the prediction. The stake must come back.
* Finding 4: config.yaml / commands.json / the Twitch token file are written with write-then-swap
  (``core/safe_write.py``), so a failed save leaves the old file whole.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))

from core import config as config_mod  # noqa: E402
from core import safe_write  # noqa: E402
from core.store import Store  # noqa: E402
from test_chat_games import Base  # noqa: E402


class _PausingConn(sqlite3.Connection):
    """A connection that stops right after the award's balance read, but only on the thread named
    in ``pause_on`` (the award thread). Lets the test start a spend inside the old race gap."""

    pause_on: str = ""
    reached = threading.Event()
    go = threading.Event()

    def execute(self, sql, *args):
        cur = super().execute(sql, *args)
        if (threading.current_thread().name == self.pause_on
                and sql.startswith("SELECT points FROM users")):
            type(self).reached.set()
            type(self).go.wait(5)
        return cur


class AwardSpendRaceTests(unittest.TestCase):
    """Finding 1: a viewer with 100 spends all 100 on a reaction while a +1 chat point is being
    written. Right answer: 1. Before the fix: 101 (the spend was undone)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "t.db", {"enabled": True, "per_message": 1, "cooldown_sec": 0})
        self.uid = self.store._get_or_create_user_sync("kick", "42", "viewer", "viewer")
        self.store._award_points_sync(self.uid, 100, "seed", "test")
        _PausingConn.pause_on = "award"
        _PausingConn.reached = threading.Event()
        _PausingConn.go = threading.Event()
        real = self.store._connect

        def connect():
            # same settings as Store._connect, with the pausing class
            conn = sqlite3.connect(str(self.store.path), check_same_thread=False, timeout=30,
                                   factory=_PausingConn)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys=ON")
            return conn

        self.store._connect = connect
        self.addCleanup(setattr, self.store, "_connect", real)

    def _race(self, award) -> int:
        t = threading.Thread(target=award, name="award")
        t.start()
        self.assertTrue(_PausingConn.reached.wait(5), "award never read the balance")
        spent = {}

        def spend():
            spent["res"] = self.store._spend_points_sync(self.uid, 100, 1, "reaction", "reaction")

        s = threading.Thread(target=spend, name="spend")
        s.start()
        time.sleep(0.3)
        # The award holds the write lock, so the spend must still be waiting here.
        self.assertTrue(s.is_alive(), "spend got in between the award's read and write")
        _PausingConn.go.set()
        t.join(10)
        s.join(10)
        self.assertEqual(spent["res"], (1, 1))
        return self.store._get_user_sync(self.uid)["points"]

    def test_payout_award_and_spend(self):
        # _award_points_sync = game payouts, refunds, the dashboard's +/- (adjust_points)
        self.assertEqual(self._race(lambda: self.store._award_points_sync(self.uid, 1, "win", "game")), 1)

    def test_chat_writer_award_and_spend(self):
        # the chat writer's batch path (_write_batch_sync -> _process_one -> _award_in)
        def award():
            with self.store._connect() as c:
                self.store._award_in(c, self.uid, 1, "chat message", "chat")
                c.commit()
        self.assertEqual(self._race(award), 1)

    def test_ledger_adds_up(self):
        self._race(lambda: self.store._award_points_sync(self.uid, 1, "win", "game"))
        with sqlite3.connect(self.store.path) as conn:
            total = conn.execute("SELECT SUM(delta) FROM points_ledger WHERE user_id=?", (self.uid,)).fetchone()[0]
        self.assertEqual(total, self.store._get_user_sync(self.uid)["points"])

    def test_unknown_user_is_a_no_op(self):
        with self.store._connect() as c:
            self.assertEqual(self.store._award_in(c, 999_999, 5, "x", "test"), 0)


class LateStakeTests(Base):
    """Finding 2: the stake is taken, then the heist / prediction is gone. Points must come back."""

    def test_heist_join_at_last_second_is_refunded(self):
        async def go():
            for n in "ab":
                await self.points(n, 100)
            await self.say("a", "!heist 50")
            real_spend = self.g.spend

            async def spend_then_tick(uid, amount, reason):
                res = await real_spend(uid, amount, reason)
                if reason == "heist stake" and self.g.heist.h and self.g.heist.h["crew"]:
                    self.clock.t += 61          # join window ends while b's stake is being taken
                    await self.g.tick()
                return res

            self.g.spend = spend_then_tick
            await self.say("b", "!join 50")
            self.g.spend = real_spend
            for _ in range(8):
                self.clock.t += 1
                await self.g.tick()
            self.assertEqual(await self.bal("b"), 100)
            self.assertTrue(any("too late" in r for r in self.replies))
        self.run_(go())

    def test_double_join_keeps_one_stake(self):
        async def go():
            for n in "ab":
                await self.points(n, 100)
            await self.say("a", "!heist 30")
            await asyncio.gather(self.say("b", "!join 30"), self.say("b", "!join 30"))
            self.assertEqual(await self.bal("b"), 70)
            crew = self.g.heist.h["crew"]
            self.assertEqual(len(crew), 2)
            self.assertEqual(sum(m["stake"] for m in crew.values()), 60)
        self.run_(go())

    def test_bet_landing_after_win_is_refunded(self):
        async def go():
            await self.points("a", 100)
            await self.points("b", 100)
            await self.say("mod", "!predict open Twist? | yes | no", mod=True)
            await self.say("a", "!predict yes 10")
            real_spend = self.g.spend

            async def spend_then_win(uid, amount, reason):
                res = await real_spend(uid, amount, reason)
                if reason == "prediction bet" and self.g.predict.p and self.g.predict.p["bets"]:
                    await self.say("mod", "!predict win yes", mod=True)  # mod settles mid-bet
                return res

            self.g.spend = spend_then_win
            await self.say("b", "!predict no 40")
            self.assertEqual(await self.bal("b"), 100)
            self.assertTrue(any("too late" in r for r in self.replies))
        self.run_(go())

    def test_two_quick_top_ups_keep_max_bet(self):
        async def go():
            await self.points("a", 10_000)
            await self.say("mod", "!predict open Twist? | yes | no", mod=True)
            cap = self.g.cfg["predict"]["max_bet"]
            await asyncio.gather(self.say("a", f"!predict yes {cap}"), self.say("a", f"!predict yes {cap}"))
            bet = next(iter(self.g.predict.p["bets"].values()))
            self.assertEqual(bet["amount"], cap)
            self.assertEqual(await self.bal("a"), 10_000 - cap)
        self.run_(go())


class SafeWriteTests(unittest.TestCase):
    """Finding 4: a save that fails half way leaves the old file whole."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def test_writes_and_leaves_no_tmp(self):
        p = self.dir / "sub" / "a.json"
        safe_write.write_text_atomic(p, '{"x": 1}')
        self.assertEqual(json.loads(p.read_text(encoding="utf-8")), {"x": 1})
        self.assertEqual([f.name for f in p.parent.iterdir()], ["a.json"])

    def test_failed_swap_keeps_old_file(self):
        p = self.dir / "commands.json"
        p.write_text('{"old": true}', encoding="utf-8")
        with mock.patch.object(safe_write.os, "replace", side_effect=OSError("power cut")):
            with self.assertRaises(OSError):
                config_mod.save_commands({"new": True}, p)
        self.assertEqual(json.loads(p.read_text(encoding="utf-8")), {"old": True})
        self.assertFalse((self.dir / "commands.json.tmp").exists())

    def test_config_and_commands_use_the_helper(self):
        calls = []
        with mock.patch.object(config_mod, "write_text_atomic", side_effect=lambda p, t: calls.append(Path(p).name)):
            config_mod.save_commands({"a": 1}, self.dir / "commands.json")
            config_mod.save_config({}, self.dir / "config.yaml")
        self.assertEqual(calls, ["commands.json", "config.yaml"])

    def test_twitch_token_file_uses_the_helper(self):
        from adapters import twitch_auth
        calls = []
        with mock.patch.object(twitch_auth, "write_text_atomic", side_effect=lambda p, t: calls.append(t)):
            auth = twitch_auth.TwitchAuth.__new__(twitch_auth.TwitchAuth)
            auth._path = self.dir / "twitch_token.json"
            auth._tok = {"access_token": "x"}
            auth._save()
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
