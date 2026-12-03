"""Merch & sponsors: core/promos.py (PromoBoard, limits, rotation, chat text), api/promo_routes.py,
and the promos message on the companion link (core/companion_link.py).

    python -m pytest tests/test_promos.py -q
"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from api.promo_routes import create_promo_router  # noqa: E402
from api.server import CoreState  # noqa: E402
from core.config import DEFAULTS, _deep_merge  # noqa: E402
from core.promos import CHAT_MAX, PromoBoard, clean_item, is_big_alert, read_settings  # noqa: E402

TOKEN = "tok-123456789abc"
HEAD = {"X-Admin-Token": TOKEN}

HOODIE = {"id": "hood", "kind": "merch", "name": "Fridge hoodie", "line": "Out now until Dec 24.",
          "link": "https://shop.example.com/fridge"}
ENERGY = {"id": "nrg", "kind": "sponsor", "name": "Example Energy", "line": "15% off your first order.",
          "code": "FRIDGE15", "link": "https://example.com/fridge", "per_hour": 2}


class Clock:
    """A clock the tests move by hand (seconds)."""

    def __init__(self, t: float = 1_000_000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t


def board(items=None, clock=None, **block) -> PromoBoard:
    """An enabled board with HOODIE and ENERGY (or ``items``), today = 2026-12-10."""
    cfg = {"promos": {"enabled": True, "items": items if items is not None else [HOODIE, ENERGY], **block}}
    return PromoBoard(cfg, clock=clock or Clock(), today=lambda: "2026-12-10")


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


class SettingsTests(unittest.TestCase):
    def test_defaults_match_what_sen_approved(self):
        s = read_settings({})
        self.assertFalse(s["enabled"])
        self.assertEqual(s["rotation"]["every_min"], 20)
        self.assertEqual(s["limits"]["gap_min"], 8)
        self.assertEqual(s["limits"]["sponsor_per_hour"], 3)
        self.assertEqual(s["limits"]["chat_per_hour"], 4)
        self.assertTrue(s["chat_with_rotation"])
        self.assertEqual(s["commands"], {"merch": "merch", "sponsor": "sponsor"})

    def test_sponsor_always_has_a_label_and_merch_never(self):
        self.assertEqual(clean_item({"kind": "sponsor", "name": "X", "label": ""})["label"], "Ad")
        self.assertEqual(clean_item({"kind": "sponsor", "name": "X", "label": "nothing"})["label"], "Ad")
        self.assertEqual(clean_item({"kind": "sponsor", "name": "X", "label": "Sponsored"})["label"], "Sponsored")
        self.assertEqual(clean_item({"kind": "merch", "name": "X", "label": "Ad"})["label"], "")

    def test_bad_links_and_dates_dropped(self):
        item = clean_item({"name": "X", "link": "javascript:alert(1)", "image_url": "data:x", "starts": "2026-13-40",
                           "picture": "../evil"})
        self.assertEqual(item["link"], "")
        self.assertEqual(item["image_url"], "")
        self.assertEqual(item["starts"], "")
        self.assertEqual(item["picture"], "evil")

    def test_numbers_clamped_and_commands_cleaned(self):
        s = read_settings({"promos": {"rotation": {"every_min": 0}, "limits": {"chat_per_hour": 999},
                                      "commands": {"merch": "!Shop", "sponsor": "!shop"}}})
        self.assertEqual(s["rotation"]["every_min"], 3)
        self.assertEqual(s["limits"]["chat_per_hour"], 30)
        self.assertEqual(s["commands"]["merch"], "shop")
        self.assertNotEqual(s["commands"]["sponsor"], "shop")

    def test_items_without_name_dropped_and_ids_unique(self):
        s = read_settings({"promos": {"items": [{"id": "a", "name": "One"}, {"id": "a", "name": "Two"}, {"name": ""}]}})
        self.assertEqual([i["name"] for i in s["items"]], ["One", "Two"])
        self.assertEqual(len({i["id"] for i in s["items"]}), 2)


class RunningTests(unittest.TestCase):
    def test_dates_decide_what_runs(self):
        b = board([{**HOODIE, "ends": "2026-12-09"}, {**ENERGY, "starts": "2026-12-11"},
                   {"id": "s", "name": "Stickers"}])
        self.assertEqual([i["id"] for i in b.running()], ["s"])

    def test_off_item_and_off_feature(self):
        b = board([{**HOODIE, "on": False}, ENERGY])
        self.assertEqual([i["id"] for i in b.running()], ["nrg"])
        b.configure({"promos": {"enabled": False, "items": [ENERGY]}})
        self.assertFalse(b.show("nrg")[0])
        self.assertEqual(b.credits_list(), [])
        self.assertEqual(b.companion_list()["items"], [])


class LimitTests(unittest.TestCase):
    def test_gap_between_promos(self):
        clock = Clock()
        b = board(clock=clock)
        self.assertTrue(b.show("hood")[0])
        ok, why = b.show("nrg")
        self.assertFalse(ok)
        self.assertIn("minutes", why)
        clock.t += 8 * 60
        self.assertTrue(b.show("nrg")[0])

    def test_force_skips_limits(self):
        b = board()
        b.show("hood")
        self.assertTrue(b.show("nrg", force=True)[0])

    def test_sponsor_caps(self):
        clock = Clock()
        b = board(clock=clock, limits={"gap_min": 0, "sponsor_per_hour": 3})
        for _ in range(2):
            self.assertTrue(b.show("nrg")[0])
        # its own per_hour (2) says no before the shared 3
        self.assertIn("its limit", b.show("nrg")[1])
        clock.t += 3600
        self.assertTrue(b.show("nrg")[0])

    def test_chat_limit_and_min_lines(self):
        clock = Clock()
        b = board(clock=clock, limits={"chat_per_hour": 1, "chat_min_lines": 3})
        sent = []

        async def on_chat(text):
            sent.append(text)

        b.on_chat = on_chat
        self.assertTrue(run(b.post_chat("one", timed=True))[0])
        b.note_chat()
        clock.t += 3601
        self.assertIn("new chat lines", run(b.post_chat("two", timed=True))[1])
        for _ in range(3):
            b.note_chat()
        self.assertTrue(run(b.post_chat("two", timed=True))[0])
        self.assertIn("this hour", run(b.post_chat("three"))[1])
        self.assertEqual(sent, ["one", "two"])


class ChatTextTests(unittest.TestCase):
    def test_sponsor_line_starts_with_label(self):
        b = board()
        text = b.chat_text(b.find("nrg"))
        self.assertTrue(text.startswith("[Ad] Example Energy:"))
        self.assertIn("Code FRIDGE15", text)
        self.assertTrue(text.endswith("https://example.com/fridge"))

    def test_code_not_repeated_when_the_line_has_it(self):
        b = board([{**ENERGY, "line": "Use code FRIDGE15 for 15% off"}])
        self.assertNotIn("Code FRIDGE15", b.chat_text(b.find("nrg")))

    def test_long_lines_fit_youtube(self):
        b = board([{**HOODIE, "line": "x" * 200}])
        text = b.chat_text(b.find("hood"))
        self.assertLessEqual(len(text), CHAT_MAX)
        self.assertTrue(text.endswith("https://shop.example.com/fridge"))

    def test_several_merch_listed(self):
        b = board([HOODIE, {"id": "s", "name": "Sticker pack", "link": "https://shop.example.com/s"}])
        self.assertTrue(b.command_text("merch").startswith("Merch: Fridge hoodie"))


class CommandTests(unittest.TestCase):
    def test_commands_answer_then_cool_down(self):
        clock = Clock()
        b = board(clock=clock)
        taken, text = b.handle_command("merch")
        self.assertTrue(taken)
        self.assertIn("Fridge hoodie", text)
        self.assertEqual(b.handle_command("merch"), (True, ""))
        clock.t += 61
        self.assertTrue(b.handle_command("merch")[1])
        self.assertEqual(b.handle_command("points"), (False, ""))

    def test_off_feature_leaves_command_free(self):
        b = board()
        b.configure({"promos": {"enabled": False}})
        self.assertEqual(b.handle_command("merch"), (False, ""))

    def test_no_sponsor_running_is_silent(self):
        b = board([HOODIE])
        self.assertEqual(b.handle_command("sponsor"), (True, ""))


class RotationTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.b = board(clock=self.clock)
        self.live = None
        self.b.live_for = lambda: self.live
        self.sent, self.chat = [], []

        async def on_change(state):
            self.sent.append(state)

        async def on_chat(text):
            self.chat.append(text)

        self.b.on_change = on_change
        self.b.on_chat = on_chat

    def tick(self):
        run(self.b.tick())

    def test_nothing_while_offline_or_early(self):
        self.tick()
        self.assertIsNone(self.b.current)
        self.live = 60.0              # live for a minute: skip_first_min is 10
        self.tick()
        self.assertIsNone(self.b.current)
        self.clock.t += 9 * 60
        self.live = 600.0
        self.tick()
        self.assertEqual(self.b.current["id"], "hood")

    def test_takes_turns_hides_and_posts_in_chat(self):
        self.live = 3600.0
        self.b.lines_since_post = 100
        self.tick()
        self.assertEqual(self.b.current["id"], "hood")
        self.assertEqual(len(self.chat), 1)
        self.clock.t += 12
        self.tick()
        self.assertIsNone(self.b.current)
        self.clock.t += 20 * 60
        self.b.lines_since_post = 100
        self.tick()
        self.assertEqual(self.b.current["id"], "nrg")
        self.assertTrue(self.chat[-1].startswith("[Ad]"))

    def test_waits_while_busy_and_after_big_alert(self):
        self.live = 3600.0
        self.b.busy = lambda: "highlight"
        self.tick()
        self.assertIsNone(self.b.current)
        self.b.busy = lambda: ""
        self.b.note_alert({"kind": "raid", "viewers": 50})
        self.tick()
        self.assertIsNone(self.b.current)
        self.clock.t += 5 * 60
        self.tick()
        self.assertIsNotNone(self.b.current)

    def test_pause(self):
        self.live = 3600.0
        self.b.paused = True
        self.tick()
        self.assertIsNone(self.b.current)

    def test_big_alerts(self):
        self.assertTrue(is_big_alert({"kind": "raid"}))
        self.assertTrue(is_big_alert({"kind": "gift", "qty": 10}))
        self.assertFalse(is_big_alert({"kind": "gift", "qty": 1}))
        self.assertTrue(is_big_alert({"kind": "bits", "amount": 5000}))
        self.assertFalse(is_big_alert({"kind": "bits", "amount": 100}))
        self.assertFalse(is_big_alert({"kind": "raid", "is_test": True}))


class ViewTests(unittest.TestCase):
    def test_credits_sponsors_first(self):
        b = board()
        out = b.credits_list()
        self.assertEqual([p["kind"] for p in out], ["sponsor", "merch"])
        self.assertEqual(out[0]["label"], "Ad")
        self.assertEqual(out[1]["link"], "shop.example.com/fridge")

    def test_companion_list_respects_discord_tick(self):
        b = board([HOODIE, {**ENERGY, "discord": False}])
        self.assertEqual([i["id"] for i in b.companion_list()["items"]], ["hood"])

    def test_media_refs_and_rename(self):
        b = board([{**HOODIE, "picture": "hoodie_pic"}])
        self.assertEqual(b.media_refs()[0]["name"], "hoodie_pic")
        self.assertEqual(b.rename_picture("hoodie_pic", None)[0]["picture"], "")


class RouteTests(unittest.TestCase):
    def setUp(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = CoreState()
        self.state.config = _deep_merge(DEFAULTS, {"points": {"admin_token": TOKEN},
                                                   "promos": {"enabled": True, "items": [HOODIE, ENERGY]}})
        self.board = PromoBoard(self.state.config, today=lambda: "2026-12-10")
        self.state.promos = self.board
        self.pushed = []

        class FakeCompanion:
            def send(_self, kind, data):
                self.pushed.append((kind, data))

        self.state.companion = FakeCompanion()
        app = FastAPI()
        app.include_router(create_promo_router(self.state, self.root))
        self.client = TestClient(app)
        self.saved = []
        import api.promo_routes as pr
        orig = pr.save_config
        pr.save_config = lambda cfg: self.saved.append(json.loads(json.dumps(cfg)))
        self.addCleanup(setattr, pr, "save_config", orig)

    def test_needs_token(self):
        self.assertEqual(self.client.get("/api/admin/promos").status_code, 401)

    def test_save_cleans_and_pushes_to_companion(self):
        body = {"enabled": True, "items": [{"kind": "sponsor", "name": "S", "label": "", "evil": 1}]}
        r = self.client.put("/api/admin/promos", headers=HEAD, json=body)
        self.assertEqual(r.status_code, 200)
        saved = self.saved[-1]["promos"]
        self.assertEqual(saved["items"][0]["label"], "Ad")
        self.assertNotIn("evil", saved["items"][0])
        self.assertEqual(self.pushed[-1][0], "promos")
        # other config blocks are kept
        self.assertEqual(self.saved[-1]["points"]["admin_token"], TOKEN)

    def test_show_over_limit_is_409_then_force(self):
        self.assertEqual(self.client.post("/api/admin/promos/show", headers=HEAD, json={"id": "hood"}).status_code, 200)
        r = self.client.post("/api/admin/promos/show", headers=HEAD, json={"id": "nrg"})
        self.assertEqual(r.status_code, 409)
        r = self.client.post("/api/admin/promos/show", headers=HEAD, json={"id": "nrg", "force": True})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["current"]["id"], "nrg")

    def test_live_card(self):
        d = self.client.get("/api/admin/promos/live", headers=HEAD).json()
        self.assertTrue(d["enabled"])
        self.assertTrue(d["sponsor_today"])
        self.assertEqual(len(d["running"]), 2)

    def test_preview_not_counted(self):
        r = self.client.post("/api/admin/promos/preview", headers=HEAD, json={"item": {"name": "Test", "kind": "sponsor"}})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.board.current["label"], "Ad")
        self.assertEqual(len(self.board.shown_log), 0)


class CompanionTests(unittest.TestCase):
    def test_promos_sent_with_the_link_and_only_newest_kept(self):
        from core.companion_link import CompanionLink

        sent = []

        async def post(url, body, headers):
            sent.append(body)
            return 200, {}

        cfg = {"companion": {"enabled": True, "url": "http://bot:3870", "key": "k" * 20}}

        async def snap():
            return {}

        link = CompanionLink(lambda: cfg, heartbeat=lambda: {}, snapshot=snap, post=post,
                             promos=lambda: {"enabled": True, "items": [{"id": "a"}]})
        link.send("promos", {"enabled": True, "items": []})
        link.send("promos", {"enabled": True, "items": [{"id": "b"}]})
        self.assertEqual(sum(1 for m in link._queue if m["type"] == "promos"), 1)
        run(link._due())
        self.assertEqual([m["data"]["items"] for m in link._queue if m["type"] == "promos"], [[{"id": "a"}]])


if __name__ == "__main__":
    unittest.main()
