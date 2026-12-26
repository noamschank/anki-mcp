"""Deck options and preferences on a fresh collection in a temp folder (never a real one).
Skipped when the anki package is not installed.
Run: uv run --python 3.13 --with anki==26.9.5 python -m unittest discover -s anki-addon/tests"""

import json
import os
import shutil
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_review import Collection, FakeMainWindow, anki_bridge  # noqa: E402
import server  # noqa: E402
import study_settings as st  # noqa: E402

README = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "README.md")
CONFIRM_KEYS = {"fsrs", "fsrs_parameters", "new_card_insertion_order", "reschedule_cards_on_change"}
WIDE_KEYS = {"new_cards_ignore_review_limit", "limits_start_from_top", "fsrs", "fsrs_health_check",
             "reschedule_cards_on_change", "custom_scheduling"}
PARAMS = [0.4, 1.2, 3.1, 15.6, 7.2, 0.53, 1.0, 0.005, 1.5, 0.12, 1.0, 1.9, 0.11, 0.29, 2.2, 0.2, 2.9, 0.5, 0.1,
          0.06, 0.15]


class DocumentationTest(unittest.TestCase):
    """Needs no Anki."""

    def test_readme_has_the_current_table(self):
        with open(README, encoding="utf-8") as f:
            text = f.read()
        self.assertIn(st.markdown().strip(), text, "run study_settings.py and paste its output into README.md")

    def test_tools_describe_every_setting(self):
        tools = {t["name"]: t for t in server.TOOLS}
        for name, table in (("set_deck_options", st.DECK_OPTIONS), ("set_preferences", st.PREFERENCES)):
            props = tools[name]["inputSchema"]["properties"]
            self.assertIn("confirm", props)
            self.assertEqual(set(props["settings"]["properties"]), {s.key for s in table if not s.readonly})
        text = tools["set_deck_options"]["description"]
        for key in (WIDE_KEYS | CONFIRM_KEYS) - {"custom_scheduling"}:
            self.assertIn(key, text)
        for t in server.TOOLS:  # some clients cut longer descriptions
            self.assertLess(len(t["description"]), 2048, t["name"])

    def test_flags(self):
        self.assertEqual({s.key for s in st.DECK_OPTIONS if s.confirm}, CONFIRM_KEYS)
        self.assertEqual({s.key for s in st.DECK_OPTIONS if s.scope == st.COLLECTION}, WIDE_KEYS)
        self.assertEqual(len(st.DECK_BY_KEY), len(st.DECK_OPTIONS))
        self.assertEqual(len(st.PREF_BY_KEY), len(st.PREFERENCES))


class FakeProfileManager:
    def __init__(self):
        self.space, self.keys, self.saved = True, {i: str(i) for i in range(1, 5)}, 0

    def spacebar_rates_card(self):
        return self.space

    def set_spacebar_rates_card(self, on):
        self.space = on

    def get_answer_key(self, ease):
        return self.keys.get(ease)

    def set_answer_key(self, ease, key):
        self.keys[ease] = key

    def save(self):
        self.saved += 1


@unittest.skipIf(Collection is None, "the anki package is not installed")
class SettingsTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.col = Collection(os.path.join(self.dir, "collection.anki2"))
        mw = FakeMainWindow(self.col)
        self.pm = mw.pm = FakeProfileManager()
        self.b = anki_bridge.AnkiBridge(mw)
        for d in ("A", "B", "Own"):
            self.b.tool_create_deck(d)
        self.did = {d: self.col.decks.id_for_name(d) for d in ("A", "B", "Own")}
        self.col.decks.set_config_id_for_deck_dict(
            self.col.decks.get(self.did["Own"]), self.col.decks.add_config_returning_id("Own preset"))
        self.b.tool_add_notes([{"fields": {"Front": "Q%d" % i, "Back": "A"}} for i in range(20)],
                              deck="A", note_type="Basic")
        self.options()  # Anki stores its time zone when a new collection is first read

    def tearDown(self):
        self.col.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def add_history(self):
        """Turn ten cards into reviews with a history, so that rescheduling has something to move."""
        start = int(time.time() * 1000) - 60 * 86400000
        for i, cid in enumerate(self.col.find_cards("deck:A")[:10]):
            self.col.db.execute("update cards set type=2, queue=2, ivl=20, factor=2500, reps=3, due=? where id=?",
                                self.col.sched.today + 5, cid)
            for j, (ivl, kind) in enumerate([(1, 0), (7, 1), (20, 1)]):
                self.col.db.execute("insert into revlog values (?,?,0,3,?,1,2500,5000,?)",
                                    start + i * 100000 + j * 8 * 86400000, cid, ivl, kind)

    def set(self, settings, deck="A", **kw):
        return self.b.tool_set_deck_options(deck, settings, **kw)

    def ok(self, settings, deck="A", **kw):
        r = self.set(settings, deck, **kw)
        self.assertNotIn("error", r)
        return r

    def options(self, deck="A"):
        return self.b.tool_get_study_settings(deck)["deck_options"]

    def snapshot(self):
        """Everything Anki stores, read without the code under test. Path -> value."""
        out = {}

        def walk(path, v):
            if isinstance(v, dict):
                for k, x in v.items():
                    if k not in ("mod", "mtime", "usn"):
                        walk(path + (str(k),), x)
            else:
                out[path] = v

        walk(("preset",), {c["id"]: c for c in self.col.decks.all_config()})
        walk(("deck",), {d["id"]: d for d in self.col.decks.all()})
        walk(("config",), {k: json.loads(v) for k, v in self.col.db.execute("select key, cast(val as text) from config")})
        walk(("card",), {r[0]: list(r[1:]) for r in self.col.db.execute(
            "select id, did, type, queue, due, ivl, factor from cards")})
        walk(("app",), {"space": self.pm.space, "keys": dict(self.pm.keys)})
        return out

    def differences(self, before):
        after = self.snapshot()
        return {k for k in set(before) | set(after) if before.get(k, "-") != after.get(k, "-")}

    # ---- every setting

    def values(self, s):
        # A random gather order excludes some sort orders (see test_combinations): end with "deck".
        if s.key == "new_card_gather_order":
            return list(s.choices)[::-1]
        return self._values(s)

    def _values(self, s):
        """Values that together cover the range of a setting."""
        special = {
            "learning_steps": [["30s", "10m", "2h", "1d"], []],
            "relearning_steps": [["1m", "3d"], []],
            "fsrs_parameters": [PARAMS, []],
            "ignore_reviews_before": ["2024-02-29", ""],
            "fsrs_optimization_search": ["deck:A -is:suspended", ""],
            "easy_days": [{"saturday": "reduced", "sunday": "minimum"}, {"saturday": "normal", "sunday": "normal"}],
            "answer_keys": [{"again": "a", "good": "g"}, {"good": ""}],
            "graduating_interval_days": [3, 1],     # not above easy_interval_days, see the test for that
            "easy_interval_days": [9999, 1],
        }
        if s.key in special:
            return special[s.key]
        if s.kind in ("int", "float"):
            middle = [] if s.kind == "int" else [round((s.lo + s.hi) / 2, 2)]
            return [int(x) if s.kind == "int" else x for x in (s.lo, s.hi)] + middle + ([None] if s.nullable else [])
        return [True, False, True] if s.kind == "bool" else list(s.choices)

    def expected(self, before, value):
        return {**before, **value} if isinstance(value, dict) else value

    # Where Anki keeps each setting (JSON names), written down here independently of the table.
    STORED = {
        "new_cards_per_day": "new.perDay", "maximum_reviews_per_day": "rev.perDay", "learning_steps": "new.delays",
        "graduating_interval_days": "new.ints", "easy_interval_days": "new.ints",
        "new_card_insertion_order": "new.order", "relearning_steps": "lapse.delays",
        "minimum_interval_days": "lapse.minInt", "leech_threshold": "lapse.leechFails",
        "leech_action": "lapse.leechAction", "new_card_gather_order": "newGatherPriority",
        "new_card_sort_order": "newSortOrder", "new_cards_order": "newMix",
        "interday_learning_order": "interdayLearningMix", "review_sort_order": "reviewOrder",
        "bury_new_siblings": "new.bury", "bury_review_siblings": "rev.bury",
        "bury_interday_learning_siblings": "buryInterdayLearning", "maximum_answer_seconds": "maxTaken",
        "show_answer_timer": "timer", "stop_timer_on_answer": "stopTimerOnAnswer",
        "seconds_to_show_question": "secondsToShowQuestion", "seconds_to_show_answer": "secondsToShowAnswer",
        "wait_for_audio": "waitForAudio", "question_action": "questionAction", "answer_action": "answerAction",
        "disable_autoplay": "autoplay", "skip_question_when_replaying_answer": "replayq",
        "desired_retention": "desiredRetention", "fsrs_parameters": "fsrsParams6",
        "fsrs_optimization_search": "weightSearch", "easy_days": "easyDaysPercentages",
        "maximum_interval_days": "rev.maxIvl", "starting_ease": "new.initialFactor", "easy_bonus": "rev.ease4",
        "interval_modifier": "rev.ivlFct", "hard_interval": "rev.hardFactor", "new_interval": "lapse.mult",
        "historical_retention": "sm2Retention", "ignore_reviews_before": "ignoreRevlogsBeforeDate",
    }
    ON_DECK = {
        "new_cards_per_day_this_deck": "newLimit", "maximum_reviews_per_day_this_deck": "reviewLimit",
        "new_cards_today_only": "newLimitToday", "maximum_reviews_today_only": "reviewLimitToday",
        "desired_retention_this_deck": "desiredRetention",
    }

    def test_every_deck_option(self):
        self.ok({"fsrs": True}, confirm=True)
        preset = str(self.col.decks.config_dict_for_deck_id(self.did["A"])["id"])
        for s in st.DECK_OPTIONS:
            if s.key in ("reschedule_cards_on_change", "custom_scheduling", "fsrs"):
                continue  # tests of their own
            for value in self.values(s):
                with self.subTest(key=s.key, value=value):
                    before, stored = self.options(), self.snapshot()
                    want = self.expected(before[s.key], value)
                    r = self.ok({s.key: value}, confirm=True)
                    self.assertEqual(r["changed"], {s.key: {"from": before[s.key], "to": want}})
                    self.assertEqual("applies_to_whole_collection" in r, s.key in WIDE_KEYS)
                    self.assertEqual(self.options(), {**before, s.key: want})
                    diff = self.differences(stored)
                    if s.key == "new_card_insertion_order":
                        diff = {p for p in diff if p[0] != "card"}
                    if want == before[s.key]:
                        self.assertEqual(diff, set())
                    elif s.key in self.STORED:
                        self.assertEqual(diff, {("preset", preset, *self.STORED[s.key].split("."))})
                    elif s.key in self.ON_DECK:
                        self.assertEqual({p[:3] for p in diff}, {("deck", str(self.did["A"]), self.ON_DECK[s.key])})
                    else:
                        self.assertIn(s.key, WIDE_KEYS)
                        self.assertEqual(({p[0] for p in diff}, len(diff)), ({"config"}, 1), diff)

    def test_table_covers_every_field_of_the_installed_anki(self):
        from anki.deck_config_pb2 import DeckConfig, UpdateDeckConfigsRequest
        fields = {s.field for s in st.DECK_OPTIONS}
        not_on_screen = {"new_per_day_minimum", "other", "fsrs_params_4", "fsrs_params_5", "fsrs_params_6"}
        self.assertEqual({f.name for f in DeckConfig.Config.DESCRIPTOR.fields} - fields, not_on_screen)
        self.assertEqual({f.name for f in UpdateDeckConfigsRequest.DESCRIPTOR.fields} - fields,
                         {"target_deck_id", "configs", "removed_config_ids", "mode", "limits"})
        for s in st.DECK_OPTIONS:  # all choices, as numbered by Anki
            if s.kind == "choice":
                enum = DeckConfig.Config.DESCRIPTOR.fields_by_name[s.field].enum_type
                self.assertEqual(sorted(s.choices.values()), sorted(v.number for v in enum.values), s.key)

    def test_every_preference(self):
        for s in st.PREFERENCES:
            for value in self.values(s):
                with self.subTest(key=s.key, value=value):
                    before, stored = self.b.tool_get_study_settings()["preferences"], self.snapshot()
                    want = self.expected(before[s.key], value)
                    r = self.b.tool_set_preferences({s.key: value}, confirm=True)
                    self.assertEqual(r.get("changed"), {s.key: {"from": before[s.key], "to": want}}, r)
                    self.assertEqual(self.b.tool_get_study_settings()["preferences"], {**before, s.key: want})
                    kinds = {p[0] for p in self.differences(stored)}
                    if want == before[s.key]:
                        self.assertEqual(kinds, set())
                    else:
                        self.assertEqual(kinds, {"app" if s.section == "desktop" else "config"})
        self.assertGreater(self.pm.saved, 0)

    def test_preferences_are_undone_together(self):
        before = self.snapshot()
        r = self.b.tool_set_preferences({"timebox_minutes": 9, "render_latex": True, "fsrs": True}, confirm=True)
        self.assertEqual(set(r["changed"]), {"timebox_minutes", "render_latex", "fsrs"})
        self.col.undo()
        self.assertEqual(self.b.tool_get_study_settings()["preferences"]["timebox_minutes"], 0)
        self.assertFalse(self.b.tool_get_study_settings()["preferences"]["fsrs"])
        self.assertEqual({p for p in self.differences(before) if p[0] != "config"}, set())

    def test_deck_options_can_be_undone(self):
        before = self.options()
        self.ok({"maximum_answer_seconds": 120, "new_cards_today_only": 3})
        self.col.undo()
        self.assertEqual(self.options(), before)

    # ---- refused calls change nothing

    def refused(self, settings, deck="A", **kw):
        before = self.snapshot()
        r = self.set(settings, deck, **kw)
        self.assertIn("error", r, settings)
        self.assertEqual(self.differences(before), set(), settings)
        return r

    def test_invalid_deck_options(self):
        bad = {"learning_steps": [["0m"], ["-1m"], ["x"], ["nan"], [True], 5, None, {"1m": 1}, ["99999d"]],
               "fsrs_parameters": [[1, 2, 3], "x", ["a"], [float("nan")] * 21, None],
               "ignore_reviews_before": ["yesterday", "2024-02-30", "2999-01-01", "1969-12-31", 20240101, None],
               "fsrs_optimization_search": [5, None, "deck:\"unclosed"],
               "easy_days": [{}, {"funday": "normal"}, {"monday": "heavy"}, {"monday": 0.5}, [1] * 7, None],
               "custom_scheduling": ["alert(1)", "", None]}
        for s in st.DECK_OPTIONS:
            values = bad["learning_steps"] if s.kind == "steps" else bad.get(s.key)
            if s.kind in ("int", "float"):
                values = [s.lo - 1, s.hi + 1, "many", True, [], float("nan"), float("inf")]
                values += [s.lo + 0.5] if s.kind == "int" else []
                values += [] if s.nullable else [None]
            elif s.kind == "bool":
                values = ["maybe", 2, None, []]
            elif s.kind == "choice":
                values = ["wrong", 0, None, []]
            self.assertTrue(values, s.key)
            for v in values:
                with self.subTest(key=s.key, value=v):
                    self.assertIn(s.key, self.refused({s.key: v}, confirm=True)["error"])

    def test_invalid_preferences(self):
        for settings in ({"next_day_starts_at_hour": 24}, {"learn_ahead_limit_minutes": 1000},
                         {"timebox_minutes": 10000}, {"timebox_minutes": 1.5}, {"render_latex": "maybe"},
                         {"answer_keys": {"okay": "1"}}, {"answer_keys": {"good": 3}}, {"answer_keys": "g"},
                         {"timebox_minutes": 5, "next_day_starts_at_hour": -1},
                         {"timebox_minutes": 5, "spacebar_rates_card": False, "colour": 1}, {}, None, "x"):
            with self.subTest(settings=settings):
                before = self.snapshot()
                self.assertIn("error", self.b.tool_set_preferences(settings))
                self.assertEqual(self.differences(before), set())

    def test_one_bad_value_among_good_ones(self):
        good = {"maximum_answer_seconds": 120, "new_cards_today_only": 3, "limits_start_from_top": True}
        for bad in ({"leech_threshold": 0}, {"no_such_key": 1}, {"fsrs_parameters": [1, 2]}):
            for only in (False, True):  # must not leave an own preset behind either
                self.refused({**good, **bad}, only_this_deck=only, confirm=True)
        self.assertIn("available", self.refused({"no_such_key": 1}))
        r = self.refused({"leech_threshold": 0, "easy_bonus": 9})  # both mistakes in one answer
        self.assertTrue("leech_threshold" in r["error"] and "easy_bonus" in r["error"])

    def test_combinations(self):
        self.refused({"graduating_interval_days": 10})  # easy interval is 4
        self.ok({"graduating_interval_days": 10, "easy_interval_days": 12})
        self.refused({"new_card_gather_order": "random_cards", "new_card_sort_order": "random"})
        self.ok({"new_card_gather_order": "random_cards", "new_card_sort_order": "order_gathered"})
        self.refused({"new_card_sort_order": "card_type_then_random"})
        self.refused({"review_sort_order": "ascending_retrievability"})  # without FSRS

    def test_value_that_anki_replaces_is_taken_back(self):
        wide = st.DECK_BY_KEY["leech_threshold"]._replace(hi=10 ** 6)
        original, st.DECK_BY_KEY["leech_threshold"] = st.DECK_BY_KEY["leech_threshold"], wide
        try:
            self.assertIn("did not accept", self.refused({"leech_threshold": 500000, "new_cards_per_day": 5})["error"])
        finally:
            st.DECK_BY_KEY["leech_threshold"] = original

    # ---- shared presets

    def test_only_this_deck(self):
        self.ok({"starting_ease": 2.1})
        b, own = self.options("B"), self.options("Own")
        r = self.ok({"maximum_answer_seconds": 200}, only_this_deck=True)
        self.assertEqual((r["preset"], "own preset" in r["note"]), ("A", True))
        self.assertEqual((self.options("B"), self.options("Own")), (b, own))
        self.assertEqual(self.options("A"), {**b, "maximum_answer_seconds": 200})
        presets = len(self.col.decks.all_config())
        r = self.ok({"maximum_answer_seconds": 100}, only_this_deck=True)  # already has its own
        self.assertEqual((len(self.col.decks.all_config()), "also_affected_decks" in r), (presets, False))

    def test_shared_preset(self):
        r = self.ok({"maximum_answer_seconds": 200})
        self.assertIn("B", r["also_affected_decks"]["top_level_decks"])
        self.assertEqual(self.options("B")["maximum_answer_seconds"], 200)
        self.assertEqual(self.options("Own")["maximum_answer_seconds"], 60)

    def test_deck_and_collection_settings_need_no_own_preset(self):
        presets = len(self.col.decks.all_config())
        r = self.ok({"new_cards_today_only": 2, "limits_start_from_top": True}, only_this_deck=True)
        self.assertNotIn("note", r)
        self.assertEqual(r["applies_to_whole_collection"], ["limits_start_from_top"])
        self.assertEqual(len(self.col.decks.all_config()), presets)
        self.assertIsNone(self.options("B")["new_cards_today_only"])
        self.assertTrue(self.options("B")["limits_start_from_top"])

    def test_expired_today_limit_stays_off(self):
        d = self.col.decks.get(self.did["A"])
        d["newLimitToday"] = {"limit": 5, "today": self.col.sched.today + 1}  # not today
        self.col.decks.save(d)
        self.assertIsNone(self.options()["new_cards_today_only"])
        self.ok({"maximum_answer_seconds": 90})
        self.assertIsNone(self.options()["new_cards_today_only"])

    def test_filtered_deck(self):
        self.col.decks.new_filtered("F")
        self.assertIn("filtered", self.set({"new_cards_per_day": 1}, "F")["error"])

    # ---- confirm and rescheduling

    def cards(self):
        return self.col.db.all("select id, due, ivl from cards order by id")

    def test_confirm(self):
        self.add_history()
        for key, value in (("fsrs", True), ("fsrs_parameters", PARAMS), ("new_card_insertion_order", "random")):
            for confirm in (False, None, "true", 1):
                self.assertIn(key, self.refused({key: value, "new_cards_per_day": 1}, confirm=confirm)["needs_confirm"])
        self.assertIn("fsrs", self.b.tool_set_preferences({"fsrs": True})["needs_confirm"])
        before = self.cards()
        r = self.ok({"fsrs": True}, confirm=True)
        self.assertEqual(r["applies_to_whole_collection"], ["fsrs"])
        self.ok({"fsrs_parameters": PARAMS, "desired_retention": 0.8, "easy_days": {"monday": "minimum"}}, confirm=True)
        self.assertEqual(self.cards(), before)  # never rescheduled by default
        self.assertNotIn("error", self.set({"fsrs": True}))  # no change, nothing to confirm

    def test_switching_fsrs_calculates_memory_states(self):
        self.add_history()
        for switch in (self.set, self.b.tool_set_preferences):
            switch({"fsrs": True}, confirm=True)
            self.assertEqual(self.col.db.scalar("""select count() from cards where data like '%"s":%'"""), 10)
            switch({"fsrs": False}, confirm=True)
            self.assertEqual(self.col.db.scalar("""select count() from cards where data like '%"s":%'"""), 0)

    def test_reschedule(self):
        self.add_history()
        change = {"desired_retention": 0.75, "reschedule_cards_on_change": True}
        self.assertIn("needs FSRS", self.refused(change, confirm=True)["error"])
        self.ok({"fsrs": True}, confirm=True)
        self.assertIn("reschedule_cards_on_change", self.refused(change)["needs_confirm"])
        self.refused({"reschedule_cards_on_change": True}, confirm=True)
        self.refused({"reschedule_cards_on_change": True, "new_cards_per_day": 3}, confirm=True)
        before = self.cards()
        r = self.ok(change, confirm=True)
        self.assertEqual(r["changed"]["reschedule_cards_on_change"], {"from": False, "to": True})
        self.assertEqual(r["rescheduled_cards"], 10)
        self.assertNotEqual(self.cards(), before)
        self.assertFalse(self.options()["reschedule_cards_on_change"])  # not remembered
        before = self.cards()
        self.ok({"desired_retention": 0.9})
        self.assertEqual(self.cards(), before)

    def test_custom_scheduling_is_read_only(self):
        self.col.set_config_string(3, "// mine")
        self.assertEqual(self.options()["custom_scheduling"], "// mine")
        self.ok({"fsrs_health_check": False, "maximum_answer_seconds": 61})
        self.assertEqual(self.options()["custom_scheduling"], "// mine")


if __name__ == "__main__":
    unittest.main()
