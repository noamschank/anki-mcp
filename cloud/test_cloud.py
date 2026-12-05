"""Tests for the cloud version on a fresh, empty collection in a temp folder (never a real one).
Run: uv run --python 3.13 --with anki==26.9.5 python -m unittest discover -s cloud"""

import os
import shutil
import sys
import tempfile
import unittest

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
        r = self.b.tool_set_preferences({"timebox_minutes": 20, "next_day_starts_at_hour": 5, "fsrs": True})
        self.assertEqual(r["changed"]["timebox_minutes"], {"from": 0, "to": 20})
        p = self.b.tool_get_study_settings()["preferences"]
        self.assertEqual((p["timebox_minutes"], p["next_day_starts_at_hour"], p["fsrs"]), (20, 5, True))
        self.assertIn("error", self.b.tool_set_preferences({"next_day_starts_at_hour": 30}))
        self.assertIn("error", self.b.tool_set_preferences({"colour": "red"}))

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

    def test_sync_without_ankiweb(self):
        self.assertIn("not connected", self.b.tool_sync()["status"])


if __name__ == "__main__":
    unittest.main()
