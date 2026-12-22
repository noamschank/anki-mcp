"""Review tools of the add-on on a fresh collection in a temp folder (never a real one), with a small
stand-in for Anki's review window. Skipped when the anki package is not installed.
Run: uv run --python 3.13 --with anki==26.9.5 python -m unittest discover -s anki-addon/tests"""

import os
import shutil
import sys
import tempfile
import time
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "claude_connector"))
import anki_bridge  # noqa: E402

try:
    from anki.collection import Collection
except ImportError:
    Collection = None


class FakeReviewer:
    """The parts of aqt.reviewer.Reviewer that the bridge uses."""

    def __init__(self, mw):
        self.mw, self.card, self._v3, self.state = mw, None, None, "question"

    def nextCard(self):
        q = self.mw.col.sched.get_queued_cards()
        self.card = self.mw.col.get_card(q.cards[0].card.id) if q.cards else None
        self._v3 = types.SimpleNamespace(states=q.cards[0].states) if q.cards else None
        self.state = "question"
        if self.card:
            self.card.start_timer()
        else:
            self.mw.state = "overview"

    refresh_if_needed = nextCard  # as if every change affected the queue

    def _answerButtonList(self):
        return ((1, "Again"), (2, "Hard"), (3, "Good"), (4, "Easy"))

    def _showAnswer(self):
        self.state = "answer"

    def _answerCard(self, ease):
        sched = self.mw.col.sched
        sched.answer_card(sched.build_answer(card=self.card, states=self._v3.states, rating=ease - 1))
        self.nextCard()


class FakeMainWindow:
    def __init__(self, col):
        self.col, self.state = col, "deckBrowser"
        self.taskman = types.SimpleNamespace(run_on_main=lambda fn: fn())
        self.reviewer = FakeReviewer(self)

    def moveToState(self, state):
        self.state = state
        if state == "review":
            self.reviewer.nextCard()


@unittest.skipIf(Collection is None, "the anki package is not installed")
class DisplacedCardTest(unittest.TestCase):
    """A learning card comes due and replaces the card the user is thinking about."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.col = Collection(os.path.join(self.dir, "collection.anki2"))
        self.b = anki_bridge.AnkiBridge(FakeMainWindow(self.col))
        self.b.tool_create_deck("Test")
        self.b.tool_set_deck_options("Test", {"learning_steps": "1s 10m"})
        self.b.tool_add_notes([{"fields": {"Front": "Q%d" % i, "Back": "A"}} for i in range(4)],
                              deck="Test", note_type="Basic")
        self.learning = self.b.tool_start_review("Test")["card"]["card_id"]
        self.shown = self.b.tool_rate_card(1, card_id=self.learning)["next_card"]["card_id"]
        time.sleep(2)
        self.b.tool_add_note("Test", "Basic", {"Front": "new", "Back": "A"})  # rebuilds the queue
        self.assertEqual(self.b.tool_get_current_card()["card"]["card_id"], self.learning)

    def tearDown(self):
        self.col.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def reviews(self, card_id):
        return self.b.tool_card_info(card_id)["reviews"]

    def test_rate(self):
        r = self.b.tool_rate_card(3, card_id=self.shown)
        self.assertEqual(r["rated"], {"card_id": self.shown, "ease": 3, "label": "Good"})
        self.assertEqual(r["next_card"]["card_id"], self.learning)
        self.assertEqual((self.reviews(self.shown), self.reviews(self.learning)), (1, 1))
        self.assertIn("error", self.b.tool_rate_card(3, card_id=self.shown))  # not twice
        self.assertEqual(self.b.tool_rate_card(3, card_id=self.learning)["rated"]["card_id"], self.learning)
        self.assertEqual(self.reviews(self.shown), 1)

    def test_bury(self):
        r = self.b.tool_bury_card(card_id=self.shown)
        self.assertEqual((r["buried"]["card_id"], r["next_card"]["card_id"]), (self.shown, self.learning))
        self.assertEqual(self.b.tool_card_info(self.shown)["status"], "buried")
        self.assertEqual(self.b.tool_card_info(self.learning)["status"], "learning")

    def test_suspend(self):
        r = self.b.tool_suspend_card(card_id=self.shown)
        self.assertEqual((r["suspended"]["card_id"], r["next_card"]["card_id"]), (self.shown, self.learning))
        self.assertEqual(self.b.tool_card_info(self.shown)["status"], "suspended")

    def test_card_that_was_never_shown_is_refused(self):
        other = next(c for c in self.col.find_cards("deck:Test") if c not in (self.shown, self.learning))
        for tool in (self.b.tool_bury_card, self.b.tool_suspend_card):
            self.assertIn("error", tool(card_id=other))
        self.assertIn("error", self.b.tool_rate_card(3, card_id=other))
        self.assertEqual(self.b.tool_card_info(other)["status"], "new")


if __name__ == "__main__":
    unittest.main()
