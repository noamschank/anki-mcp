"""Tests for the cloud version on a fresh, empty collection in a temp folder (never a real one).
Run: uv run --python 3.13 --with anki==26.9.5 python -m unittest discover -s cloud"""

import json
import os
import shutil
import socket
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "anki-addon", "claude_connector"))
sys.path.insert(0, HERE)
import cloud_app  # noqa: E402


class CloudBridgeTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.b = cloud_app.CloudBridge(self.dir)
        self.assertEqual(self.b.tool_create_deck("Test::Sub")["status"], "created")
        notes = [{"fields": {"Front": "Frage %d" % i, "Back": "Antwort %d" % i}} for i in range(3)]
        res = self.b.tool_add_notes(notes, deck="Test::Sub", note_type="Basic")
        self.assertEqual(res["summary"]["added"], 3, res)

    def tearDown(self):
        self.b.stopping = True
        self.b.shutdown()
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_review_flow(self):
        self.assertFalse(self.b.tool_get_current_card()["active"])
        r = self.b.tool_start_review("sub")  # partial deck name
        self.assertEqual(r["deck"], "Test::Sub")
        first = r["card"]
        self.assertTrue(first["front"].startswith("Frage"))
        self.assertEqual(set(first["buttons"]), {"1 Again", "2 Hard", "3 Good", "4 Easy"})
        self.assertIn("error", self.b.tool_rate_card(3, card_id=1))  # wrong card guard
        r = self.b.tool_rate_card(4, card_id=first["card_id"])  # Easy: a new card graduates
        self.assertNotEqual(r["next_card"]["card_id"], first["card_id"])
        self.assertEqual(self.b.tool_card_info(first["card_id"])["status"], "review")
        self.assertEqual(self.b.tool_card_info(first["card_id"])["reviews"], 1)
        r = self.b.tool_undo_last_rating()
        self.assertEqual(r["card"]["card_id"], first["card_id"])
        self.assertEqual(self.b.tool_card_info(first["card_id"])["reviews"], 0)

    def test_each_button_matches_its_rating(self):
        from anki.scheduler_pb2 import CardAnswer
        seen = []
        orig = self.b.col.sched.build_answer
        self.b.col.sched.build_answer = lambda **kw: (seen.append(kw["rating"]), orig(**kw))[1]
        for ease in (1, 2, 3, 4):
            card = self.b.tool_start_review("Test::Sub")["card"]
            self.b.tool_rate_card(ease, card_id=card["card_id"])
            self.b.tool_undo_last_rating()
        self.assertEqual(seen, [CardAnswer.AGAIN, CardAnswer.HARD, CardAnswer.GOOD, CardAnswer.EASY])

    def displace(self, position=0):
        """Show a card, then let a learning card become due and rebuild the queue, as a sync does.
        position: how many cards of the main queue stand before the shown one."""
        self.b.tool_set_deck_options("Test::Sub", {"learning_steps": "1s 10m"})
        learning = self.b.tool_start_review("Test::Sub")["card"]
        shown = self.b.tool_rate_card(1, card_id=learning["card_id"])["next_card"]
        self.assertNotEqual(shown["card_id"], learning["card_id"])
        if position:
            self.b.col.sched.reposition_new_cards([shown["card_id"]], starting_from=100, step_size=1,
                                                  randomize=False, shift_existing=False)
        time.sleep(2)
        self.b.col.update_card(self.b.col.get_card(learning["card_id"]))
        self.assertEqual(self.b.tool_get_current_card()["card"]["card_id"], learning["card_id"])
        return shown["card_id"], learning["card_id"]

    def reviews(self, card_id):
        return self.b.tool_card_info(card_id)["reviews"]

    def test_rate_shown_card_after_a_learning_card_came_due(self):
        for position in (0, 1):
            with self.subTest(position=position):
                shown, learning = self.displace(position)
                r = self.b.tool_rate_card(4, card_id=shown)
                self.assertEqual(r["rated"], {"card_id": shown, "ease": 4, "label": "Easy"})
                self.assertEqual(r["next_card"]["card_id"], learning)
                self.assertEqual((self.reviews(shown), self.reviews(learning)), (1, 1))
                self.assertIn("error", self.b.tool_rate_card(4, card_id=shown))  # not twice
                self.assertEqual(self.reviews(shown), 1)
                self.assertTrue(self.b.tool_undo_last_rating()["undone"])
                self.assertEqual(self.reviews(shown), 0)
                self.tearDown()
                self.setUp()

    def test_bury_and_suspend_shown_card_after_a_learning_card_came_due(self):
        for name, status in (("tool_bury_card", "buried"), ("tool_suspend_card", "suspended")):
            with self.subTest(status=status):
                shown, learning = self.displace()
                tool = getattr(self.b, name)
                r = tool(card_id=shown)
                self.assertEqual(r[status]["card_id"], shown)
                self.assertEqual(r["next_card"]["card_id"], learning)
                self.assertEqual(self.b.tool_card_info(shown)["status"], status)
                self.assertNotIn(self.b.tool_card_info(learning)["status"], ("buried", "suspended"))
                self.assertIn("error", tool(card_id=shown))  # no longer in the queue
                self.tearDown()
                self.setUp()

    def test_rate_displaced_card_after_restart(self):
        shown, _ = self.displace()
        self.b.shutdown()
        self.b = cloud_app.CloudBridge(self.dir)
        self.assertEqual(self.b.tool_rate_card(3, card_id=shown)["rated"]["card_id"], shown)
        self.assertEqual(self.reviews(shown), 1)

    def test_card_that_was_never_shown_is_refused(self):
        shown, learning = self.displace()
        other = next(c["card_id"] for c in self.b.tool_search_cards("deck:Test::Sub")["cards"]
                     if c["card_id"] not in (shown, learning))
        self.assertIn("error", self.b.tool_rate_card(3, card_id=other))
        self.assertEqual(self.reviews(other), 0)

    def test_bury_suspend_and_undo(self):
        first = self.b.tool_start_review("Test::Sub")["card"]
        r = self.b.tool_bury_card(card_id=first["card_id"])
        self.assertEqual(r["buried"]["card_id"], first["card_id"])
        self.assertEqual(self.b.tool_card_info(first["card_id"])["status"], "buried")
        self.b.tool_undo_last_rating()
        r = self.b.tool_suspend_card(whole_note=True)
        self.assertEqual(self.b.tool_card_info(first["card_id"])["status"], "suspended")
        self.assertEqual(self.b.tool_unsuspend_card([first["card_id"]])["unsuspended"], [first["card_id"]])

    def test_restart_keeps_review_and_data(self):
        first = self.b.tool_start_review("Test::Sub")["card"]
        self.b.shutdown()
        self.b = cloud_app.CloudBridge(self.dir)
        self.assertEqual(self.b.tool_get_current_card()["card"]["card_id"], first["card_id"])
        self.assertEqual(self.b.tool_search_cards("Frage*")["total"], 3)

    def test_duplicates_and_delete_guard(self):
        dup = self.b.tool_add_note("Test::Sub", "Basic", {"Front": "Frage 0", "Back": "x"})
        self.assertEqual(dup["status"], "duplicate")
        nid = self.b.tool_search_cards("Frage 1")["cards"][0]["note_id"]
        self.assertIn("error", self.b.tool_delete_notes([nid]))
        self.assertEqual(self.b.tool_delete_notes([nid], confirm=True)["deleted_cards"], 1)

    def test_preferences(self):
        s = self.b.tool_get_study_settings()
        self.assertTrue(s["anki_version"])
        self.assertEqual(s["preferences"]["next_day_starts_at_hour"], 4)
        r = self.b.tool_set_preferences({"timebox_minutes": 20, "next_day_starts_at_hour": 5, "fsrs": True},
                                        confirm=True)
        self.assertEqual(r["changed"]["timebox_minutes"], {"from": 0, "to": 20})
        p = self.b.tool_get_study_settings()["preferences"]
        self.assertEqual((p["timebox_minutes"], p["next_day_starts_at_hour"], p["fsrs"]), (20, 5, True))
        self.assertIn("error", self.b.tool_set_preferences({"next_day_starts_at_hour": 30}))
        self.assertIn("error", self.b.tool_set_preferences({"colour": "red"}))
        # kept in the desktop app, so the cloud version neither shows nor accepts them
        self.assertNotIn("answer_keys", p)
        r = self.b.tool_set_preferences({"timebox_minutes": 30, "spacebar_rates_card": False})
        self.assertIn("only the add-on", r["error"])
        self.assertEqual(self.b.tool_get_study_settings()["preferences"]["timebox_minutes"], 20)

    def test_answer_time_is_limited_by_the_deck_option(self):
        for seconds in (120, 30):
            self.b.tool_set_deck_options("Test::Sub", {"maximum_answer_seconds": seconds})
            card = self.b.tool_start_review("Test::Sub")["card"]["card_id"]
            self.b.shown[card] = time.time() - 3600
            self.b.tool_rate_card(4, card_id=card)
            self.assertEqual(self.b.col.db.scalar("select time from revlog order by id desc limit 1"), seconds * 1000)

    def test_deck_options_shared_preset(self):
        self.b.tool_create_deck("Other")
        s = self.b.tool_get_study_settings("Test::Sub")
        self.assertEqual(s["deck_options"]["learning_steps"], ["1m", "10m"])
        self.assertIn("Other", s["preset_also_used_by"]["top_level_decks"])
        r = self.b.tool_set_deck_options("Test::Sub", {"new_cards_per_day": 7, "learning_steps": "1m 1h 1d",
                                                       "new_cards_order": "before_reviews"})
        self.assertIn("Other", r["also_affected_decks"]["top_level_decks"])
        self.assertEqual(self.b.tool_get_study_settings("Other")["deck_options"]["new_cards_per_day"], 7)
        # only this deck: gets its own preset, the other deck keeps its value
        r = self.b.tool_set_deck_options("sub", {"new_cards_per_day": 3}, only_this_deck=True)
        self.assertIn("own preset", r["note"])
        self.assertEqual(self.b.tool_get_study_settings("Other")["deck_options"]["new_cards_per_day"], 7)
        s = self.b.tool_get_study_settings("Test::Sub")
        self.assertEqual(s["deck_options"]["new_cards_per_day"], 3)
        self.assertEqual(s["deck_options"]["learning_steps"], ["1m", "1h", "1d"])
        self.assertEqual(s["deck_options"]["new_cards_order"], "before_reviews")
        # validation
        self.assertIn("error", self.b.tool_set_deck_options("Test::Sub", {"desired_retention": 1.5}))
        self.assertIn("error", self.b.tool_set_deck_options("Test::Sub", {"wrong": 1}))
        self.assertIn("error", self.b.tool_set_deck_options("Nope", {"new_cards_per_day": 1}))

    # ---- study statistics
    def day_start(self, days_ago=0):
        """Beginning of a study day in ms: Anki's day boundary, in local time."""
        end = datetime.fromtimestamp(self.b.col.sched.day_cutoff)
        return int((end - timedelta(days=days_ago + 1)).timestamp() * 1000)

    def log_review(self, at, card_id, ease=3, ms=6000, kind=1):
        self.b.col.db.execute("insert into revlog (id, cid, usn, ease, ivl, lastIvl, factor, time, type) "
                              "values (?, ?, -1, ?, 1, 1, 2500, ?, ?)", at, card_id, ease, ms, kind)

    def cards(self, deck="Test::Sub"):
        return sorted(c["card_id"] for c in self.b.tool_search_cards("", deck=deck)["cards"])

    def add_card(self, deck):
        self.b.tool_create_deck(deck)
        return self.b.tool_add_note(deck, "Basic", {"Front": "in " + deck, "Back": "x"})["card_ids"][0]

    def test_stats_without_reviews(self):
        empty = {"reviews": 0, "cards": 0, "study_minutes": 0, "ratings": {"Again": 0, "Hard": 0, "Good": 0, "Easy": 0},
                 "first_review": None, "last_review": None}
        self.assertEqual(self.b.tool_get_study_stats(),
                         {"deck": "all decks", "days": 1, "total": empty, "by_deck": [], "sessions": []})
        r = self.b.tool_get_study_stats(deck="Test", days=7)
        self.assertEqual((r["total"], r["by_deck"], r["by_day"]), (empty, [], []))
        self.assertNotIn("sessions", r)

    def test_stats_count_and_time(self):
        a, b, c = self.cards()
        t = self.day_start() + 3600 * 1000
        self.log_review(t, a, ease=1, ms=30000)
        self.log_review(t + 60000, a, ease=3, ms=15000)
        self.log_review(t + 120000, b, ease=2, ms=45000)
        self.log_review(t + 1800000, c, ease=4, ms=60000)
        self.log_review(t + 3600000, c, ease=0, ms=0, kind=4)  # rescheduled by hand: not a review
        total = self.b.tool_get_study_stats()["total"]
        self.assertEqual((total["reviews"], total["cards"], total["study_minutes"]), (4, 3, 3.5))  # 0.5 + 1 + 1, break, 1
        self.assertEqual(total["ratings"], {"Again": 1, "Hard": 1, "Good": 1, "Easy": 1})
        self.assertNotIn("span_minutes", total)
        self.assertEqual(datetime.fromisoformat(total["first_review"]).timestamp(), t // 1000)
        self.assertEqual(datetime.fromisoformat(total["last_review"]).timestamp(), t // 1000 + 1800)

    def test_stats_of_real_ratings(self):
        for seconds in (30, 600):  # the second answer time is capped at a minute
            card = self.b._current() or self.b.tool_start_review("Test::Sub")["card"]
            self.b.shown[card["card_id"]] = time.time() - seconds
            self.b.tool_rate_card(4, card_id=card["card_id"])
        times = self.b.col.db.list("select time from revlog order by id")
        self.assertEqual([round(ms / 1000) for ms in times], [30, 60])
        total = self.b.tool_get_study_stats()["total"]
        # The second rating followed at once, so only the first card's answer time counts.
        self.assertEqual((total["reviews"], total["ratings"]["Easy"], total["study_minutes"]), (2, 2, 0.5))

    def test_stats_day_begins_at_ankis_hour(self):
        a, b, _ = self.cards()
        start = self.day_start()
        self.assertEqual(datetime.fromtimestamp(start / 1000).hour, 4)
        self.log_review(start - 1, a)
        self.log_review(start, b)
        self.assertEqual(self.b.tool_get_study_stats()["total"]["reviews"], 1)
        r = self.b.tool_get_study_stats(days=2)
        self.assertEqual([d["reviews"] for d in r["by_day"]], [1, 1])
        self.b.tool_set_preferences({"next_day_starts_at_hour": 2})  # both are now on the same day
        if datetime.now().hour not in (2, 3):  # between the two hours, "today" itself moves
            self.assertEqual(self.b.tool_get_study_stats()["total"]["reviews"], 2)

    def test_stats_deck_filter_and_deck_split(self):
        sub = self.cards()[0]
        top, similar = self.add_card("Test"), self.add_card("Testament")
        for i, cid in enumerate((sub, sub, top, similar)):
            self.log_review(self.day_start() + i * 30000, cid, ms=30000)
        r = self.b.tool_get_study_stats()
        self.assertEqual(r["total"]["reviews"], 4)
        self.assertEqual(r["by_deck"], [{"deck": "Test", "reviews": 1, "study_minutes": 0.5},
                                        {"deck": "Test::Sub", "reviews": 2, "study_minutes": 1.0},
                                        {"deck": "Testament", "reviews": 1, "study_minutes": 0.5}])
        r = self.b.tool_get_study_stats(deck="test")  # with subdecks, but not decks that only start the same
        self.assertEqual((r["deck"], r["total"]["reviews"], r["total"]["cards"]), ("Test", 3, 2))
        self.assertEqual([d["deck"] for d in r["by_deck"]], ["Test", "Test::Sub"])
        self.assertEqual(self.b.tool_get_study_stats(deck="::sub")["total"]["reviews"], 2)  # partial name
        self.assertEqual(len(self.b.tool_get_study_stats(deck="tes")["candidates"]), 3)
        self.assertIn("error", self.b.tool_get_study_stats(deck="Nope"))

    def test_stats_several_days(self):
        a, b, _ = self.cards()
        for days_ago, cid, ms in ((0, a, 60000), (2, a, 30000), (2, b, 30000), (3, b, 60000)):
            self.log_review(self.day_start(days_ago) + (3600 if cid == a else 7200) * 1000, cid, ms=ms)
        r = self.b.tool_get_study_stats(days=3)  # today and the two days before
        self.assertEqual((r["total"]["reviews"], r["total"]["cards"], r["total"]["study_minutes"]), (3, 2, 2.0))  # an hour apart
        today = datetime.fromtimestamp(self.day_start() / 1000).date()
        self.assertEqual([d["date"] for d in r["by_day"]], [str(today - timedelta(days=2)), str(today)])
        self.assertEqual([(d["reviews"], d["cards"], d["study_minutes"]) for d in r["by_day"]],
                         [(2, 2, 1.0), (1, 1, 1.0)])
        self.assertEqual(self.b.tool_get_study_stats(days=4)["total"]["reviews"], 4)
        self.assertNotIn("by_day", self.b.tool_get_study_stats())
        for bad in (0, 366, "x"):
            self.assertIn("error", self.b.tool_get_study_stats(days=bad))

    def log_minutes(self, *reviews):
        """Log reviews of (minutes since the day began, card), each with an answer time of 30 seconds."""
        for minutes, cid in reviews:
            self.log_review(self.day_start() + round(minutes * 60000), cid, ms=30000)

    def sessions(self, **kwargs):
        """The sessions as (start, end, study minutes, reviews), start and end in minutes since the day began."""
        def at(iso):
            return round((datetime.fromisoformat(iso).timestamp() - self.day_start() / 1000) / 60, 2)
        return [(at(s["start"]), at(s["end"]), s["study_minutes"], s["reviews"])
                for s in self.b.tool_get_study_stats(**kwargs)["sessions"]]

    def test_stats_gap_of_exactly_the_break_counts(self):
        a, b, _ = self.cards()
        self.log_minutes((10, a), (15, b))
        self.assertEqual(self.b.tool_get_study_stats()["total"]["study_minutes"], 5.5)
        self.assertEqual(self.sessions(), [(9.5, 15, 5.5, 2)])

    def test_stats_gap_just_over_the_break(self):
        a, b, _ = self.cards()
        self.log_review(self.day_start() + 600000, a, ms=30000)
        self.log_review(self.day_start() + 900001, b, ms=30000)  # 5 minutes and a millisecond later
        self.assertEqual(self.b.tool_get_study_stats()["total"]["study_minutes"], 1.0)
        self.assertEqual([s[2:] for s in self.sessions()], [(0.5, 1), (0.5, 1)])

    def test_stats_long_break_between_two_sessions(self):
        a, b, c = self.cards()
        self.log_minutes((10, a), (13, b), (17, c), (137, a), (140, b))
        self.assertEqual(self.b.tool_get_study_stats()["total"]["study_minutes"], 11.0)
        self.assertEqual(self.sessions(), [(9.5, 17, 7.5, 3), (136.5, 140, 3.5, 2)])

    def test_stats_changing_decks_is_not_a_break(self):
        a, other = self.cards()[0], self.add_card("Other")
        self.log_minutes((10, a), (14, other), (18, a))
        r = self.b.tool_get_study_stats()
        self.assertEqual(r["total"]["study_minutes"], 8.5)
        self.assertEqual([(d["deck"], d["study_minutes"]) for d in r["by_deck"]], [("Other", 4.0), ("Test::Sub", 4.5)])
        self.assertEqual(self.sessions(), [(9.5, 18, 8.5, 3)])
        # The filter leaves the times as they are, but only this deck's reviews make its sessions.
        self.assertEqual(self.b.tool_get_study_stats(deck="Test::Sub")["total"]["study_minutes"], 4.5)
        self.assertEqual(self.sessions(deck="Test::Sub"), [(9.5, 10, 0.5, 1), (14, 18, 4.0, 1)])
        self.assertEqual(self.sessions(deck="Other"), [(10, 14, 4.0, 1)])

    def test_stats_study_time_starts_anew_each_day(self):
        a, b, c = self.cards()
        self.log_minutes((-3, a), (-1, b), (1, c))  # two minutes apart, across the day boundary
        r = self.b.tool_get_study_stats(days=2)
        self.assertEqual([d["study_minutes"] for d in r["by_day"]], [2.5, 0.5])
        self.assertEqual((r["total"]["study_minutes"], r["by_deck"][0]["study_minutes"]), (3.0, 3.0))
        self.assertEqual(self.b.tool_get_study_stats()["total"]["study_minutes"], 0.5)  # the same without yesterday

    def test_stats_break_minutes(self):
        a, b, c = self.cards()
        self.log_minutes((10, a), (12, b), (22, c))
        for minutes, study, blocks in ((1, 1.5, 3), (2, 3.0, 2), (5, 3.0, 2), (10, 12.5, 1), (60, 12.5, 1)):
            r = self.b.tool_get_study_stats(break_minutes=minutes)
            self.assertEqual((r["total"]["study_minutes"], len(r["sessions"])), (study, blocks), minutes)
        for bad in (0, 61, -5, "x"):
            self.assertIn("break_minutes", self.b.tool_get_study_stats(break_minutes=bad)["error"])

    def test_stats_filtered_deck_and_deleted_card(self):
        a, b, _ = self.cards()
        self.log_review(self.day_start(), a)
        self.log_review(self.day_start() + 1000, b)
        col = self.b.col
        filtered = col.sched.get_or_create_filtered_deck(0)
        filtered.name = "Cram"
        del filtered.config.search_terms[1:]
        filtered.config.search_terms[0].search = "cid:%d" % a
        filtered.config.search_terms[0].limit = 10
        col.sched.add_or_update_filtered_deck(filtered)
        self.assertNotEqual(col.get_card(a).odid, 0)
        r = self.b.tool_get_study_stats(deck="Test::Sub")
        self.assertEqual([(d["deck"], d["reviews"]) for d in r["by_deck"]], [("Test::Sub", 2)])
        self.assertIn("filtered", self.b.tool_get_study_stats(deck="Cram")["error"])
        self.b.tool_delete_notes([col.get_card(b).nid], confirm=True)
        r = self.b.tool_get_study_stats()
        self.assertEqual(r["total"]["reviews"], 2)
        self.assertEqual([(d["deck"], d["reviews"]) for d in r["by_deck"]], [("(deleted cards)", 1), ("Test::Sub", 1)])
        self.assertEqual(self.b.tool_get_study_stats(deck="Test::Sub")["total"]["reviews"], 1)

    def test_sync_without_sync_server(self):
        self.assertIn("not connected", self.b.tool_sync()["status"])

    def test_old_ankiweb_key_is_forgotten(self):
        self.b.shutdown()
        path = os.path.join(self.dir, "cloud.json")
        with open(path, "w") as f:
            json.dump({"auth": {"hkey": "secret", "endpoint": None, "user": "a@b.c"}, "deck": "Test::Sub"}, f)
        self.b = cloud_app.CloudBridge(self.dir)
        with open(path) as f:
            self.assertEqual(json.load(f), {"deck": "Test::Sub"})


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class SyncServerTest(unittest.TestCase):
    """The real Anki sync server, the proxy in front of it, a "device" and the connector's copy."""

    USER = "me:correct-horse"

    def setUp(self):
        from anki.collection import Collection
        import server
        self.dir = tempfile.mkdtemp()
        self.sync = cloud_app.SyncServer(self.dir, self.USER, free_port())
        self.sync.wait_ready()
        self.b = cloud_app.CloudBridge(os.path.join(self.dir, "connector"), self.sync.endpoint, self.USER)
        self.connector = server.ConnectorServer(self.b, os.path.join(self.dir, "state.json"), free_port())
        proxy = cloud_app.make_sync_proxy(self.sync.port, self.connector)
        for prefix in cloud_app.SYNC_PREFIXES:
            self.connector.prefix_routes[prefix] = proxy
        self.connector.start()
        # The user's computer: syncs through the connector's public address, like a real device.
        self.public = "http://127.0.0.1:%d/" % self.connector.port
        self.device = Collection(os.path.join(self.dir, "device.anki2"))
        did = self.device.decks.id("Spanish")
        for i in range(3):
            n = self.device.new_note(self.device.models.by_name("Basic"))
            n["Front"], n["Back"] = "palabra %d" % i, "word %d" % i
            self.device.add_note(n, did)

    def tearDown(self):
        self.device.close()
        self.b.shutdown()
        self.connector.stop()
        self.sync.stop()
        shutil.rmtree(self.dir, ignore_errors=True)

    def device_sync(self, upload_if_needed: bool = False) -> int:
        auth = self.device.sync_login("me", "correct-horse", self.public)
        out = self.device.sync_collection(auth, sync_media=False)
        if out.required in (out.FULL_UPLOAD, out.FULL_SYNC, out.FULL_DOWNLOAD):
            self.device.close_for_full_sync()
            self.device.full_upload_or_download(auth=auth, server_usn=None,
                                                upload=upload_if_needed and out.required != out.FULL_DOWNLOAD)
            self.device.reopen(after_full_sync=True)
        return out.required

    def test_connector_never_uploads_to_an_empty_server(self):
        self.b.tool_add_note("Default", "Basic", {"Front": "only on the server", "Back": "x"})
        self.assertIn("nothing was uploaded", self.b.tool_sync()["status"])

    def test_round_trip_through_the_proxy(self):
        self.device_sync(upload_if_needed=True)  # first sync from the computer: upload
        self.assertIn("downloaded", self.b.tool_sync()["status"])
        self.assertEqual(self.b.tool_search_cards("deck:Spanish")["total"], 3)
        card = self.b.tool_start_review("Spanish")["card"]
        self.b.tool_rate_card(3, card_id=card["card_id"])
        self.assertEqual(self.b.tool_end_review()["status"], "ended")  # syncs
        self.assertEqual(self.b.last_sync_result, "synced")
        self.device_sync()
        self.assertEqual(self.device.db.scalar("select count() from revlog where cid=?", card["card_id"]), 1)

    def test_stats_include_reviews_from_other_devices(self):
        self.device_sync(upload_if_needed=True)
        self.b.tool_sync()
        sched = self.device.sched
        self.device.decks.select(self.device.decks.id("Spanish"))
        head = sched.get_queued_cards().cards[0]
        card = self.device.get_card(head.card.id)
        card.start_timer()
        sched.answer_card(sched.build_answer(card=card, states=head.states, rating=2))
        self.device_sync()
        self.b.last_sync = 0  # the last sync is a while ago
        self.assertEqual(self.b.tool_get_study_stats(deck="Spanish")["total"]["ratings"]["Good"], 1)

    def test_wrong_sync_password_counts_towards_lockout(self):
        for _ in range(5):
            with self.assertRaises(Exception):
                self.device.sync_login("me", "wrong", self.public)
        self.assertTrue(self.connector.too_many_failures())
        with self.assertRaises(Exception):  # now even the right password is refused for a while
            self.device.sync_login("me", "correct-horse", self.public)

    def test_proxy_marks_the_end_of_an_answer(self):
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", self.connector.port, timeout=5)
        c.request("POST", "/sync/hostKey", body=b"{}")  # refused, but answered by the sync server
        r = c.getresponse()
        self.assertTrue(r.getheader("Content-Length") or r.getheader("Transfer-Encoding") == "chunked")
        r.read()
        c.close()
        self.device_sync(upload_if_needed=True)
        c = http.client.HTTPConnection("127.0.0.1", self.connector.port, timeout=5)
        key = self.device.sync_login("me", "correct-horse", self.public).hkey
        c.request("POST", "/sync/download", body=b"\x28\xb5\x2f\xfd\x04\x00\x11\x00\x00{}" + b"", headers={
            "anki-sync": json.dumps({"v": 11, "k": key, "c": "test", "s": "abc"})})
        r = c.getresponse()
        self.assertTrue(r.getheader("Content-Length") or r.getheader("Transfer-Encoding") == "chunked")
        r.read()  # raises IncompleteRead if the end is missing
        c.close()

    def test_proxy_keeps_the_connection_open(self):
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", self.connector.port, timeout=5)
        c.connect()
        sock = c.sock
        for body in (b"{}", iter([b"{", b"}"]), b"{}"):  # with a length and in chunks
            c.request("POST", "/sync/hostKey", body=body, encode_chunked=not isinstance(body, bytes),
                      headers={} if isinstance(body, bytes) else {"Transfer-Encoding": "chunked"})
            r = c.getresponse()
            r.read()
            self.assertNotEqual(r.status, 502)
            self.assertIs(c.sock, sock)
        c.request("POST", "/sync/hostKey", body=b"{}", headers={"Connection": "close"})
        r = c.getresponse()
        self.assertEqual(r.getheader("Connection"), "close")
        r.read()
        c.close()

    def test_proxy_checks_the_host(self):
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", self.connector.port, timeout=5)
        c.request("POST", "/sync/hostKey", body=b"x", headers={"Host": "evil.example"})
        self.assertEqual(c.getresponse().status, 421)
        c.close()


if __name__ == "__main__":
    unittest.main()
