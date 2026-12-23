"""Tool implementations that drive Anki's own reviewer. All Anki access runs on the main thread."""

from __future__ import annotations

import html
import re
import threading
import time
from bisect import bisect_right
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

EASE_NAMES = {1: "Again", 2: "Hard", 3: "Good", 4: "Easy"}

# ---------------------------------------------------------------- HTML -> speakable text

_BLOCK = re.compile(r"<\s*(br|/p|/div|/li|/h\d|/tr|hr)[^>]*>", re.I)
_LI = re.compile(r"<\s*li[^>]*>", re.I)
_DROP = re.compile(r"<\s*(style|script)[^>]*>.*?<\s*/\s*\1\s*>", re.I | re.S)
_IMG = re.compile(r"<\s*img[^>]*>", re.I)
_TAG = re.compile(r"<[^>]+>")
_SOUND = re.compile(r"\[sound:[^\]]*\]|\[anki:[^\]]*\]")
_ANSWER_SPLIT = re.compile(r"<hr[^>]*id\s*=\s*['\"]?answer['\"]?[^>]*>", re.I)
_ISOLATE = re.compile("[⁦-⁩]")


def html_to_text(s: str) -> str:
    s = _DROP.sub("", s or "")
    s = _SOUND.sub("", s)
    s = _IMG.sub(" [image] ", s)
    s = _LI.sub("\n• ", s)
    s = _BLOCK.sub("\n", s)
    s = _TAG.sub("", s)
    s = html.unescape(s).replace("\xa0", " ")
    out: List[str] = []
    for line in (re.sub(r"[ \t]+", " ", x).strip() for x in s.splitlines()):
        if line or (out and out[-1]):
            out.append(line)
    return "\n".join(out).strip()


def split_back(answer_html: str) -> str:
    parts = _ANSWER_SPLIT.split(answer_html or "", maxsplit=1)
    return parts[1] if len(parts) == 2 else (answer_html or "")


# ---------------------------------------------------------------- bridge


class AnkiBridge:
    def __init__(self, mw: Any):
        self.mw = mw
        self.shown: Dict[int, float] = {}  # card_id -> when it was first returned; until it is rated

    # Run fn on Qt's main thread and wait for the result.
    def on_main(self, fn: Callable[[], Any], timeout: float = 20) -> Any:
        done, box = threading.Event(), {}

        def run() -> None:
            try:
                box["value"] = fn()
            except Exception as e:  # re-raised in the server thread
                box["error"] = e
            finally:
                done.set()

        self.mw.taskman.run_on_main(run)
        if not done.wait(timeout):
            raise RuntimeError("Anki did not respond in time (is a dialog open?)")
        if "error" in box:
            raise box["error"]
        return box.get("value")

    def anki_ready(self) -> bool:
        try:
            return bool(self.on_main(lambda: self.mw.col is not None, timeout=5))
        except Exception:
            return False

    # ---- helpers (main thread only)
    def _col(self) -> Any:
        if self.mw.col is None:
            raise RuntimeError("No Anki profile is open.")
        return self.mw.col

    def _reviewer(self) -> Any:
        r = self.mw.reviewer
        if self.mw.state != "review" or not r or not r.card:
            return None
        return r

    def _displaced(self, card_id: int) -> Optional[Tuple[Any, Any]]:
        """A card that was shown and not yet rated, but is no longer the current one: Anki puts a
        learning card first once it is due and something (a sync, a new note) rebuilds the queue.
        Returns the card and its scheduling states."""
        if card_id not in self.shown:
            return None
        col = self._col()
        for qc in col.sched.get_queued_cards(fetch_limit=9999).cards:
            if qc.card.id == card_id:
                return col.get_card(qc.card.id), qc.states
        return None

    def _answer(self, card: Any, states: Any, ease: int, displaced: bool) -> Any:
        """Rate a card without Anki's review window."""
        col = self._col()
        undo_step = None
        if displaced:
            # Anki only accepts answers for the front of its built queue. Writing the card back
            # unchanged drops that queue; it is rebuilt after the answer.
            col.update_card(card)
            undo_step = col.undo_status().last_step
        # Answer time for Anki's statistics: since the card was first shown, at most a minute.
        card.timer_started = max(self.shown.pop(card.id, time.time()), time.time() - 60)
        # Anki's CardAnswer ratings are 0-based (AGAIN=0 … EASY=3); the buttons are 1-4.
        changes = col.sched.answer_card(col.sched.build_answer(card=card, states=states, rating=ease - 1))
        if undo_step is not None:
            changes = col.merge_undo_entries(undo_step)  # one undo takes back both steps
        return changes

    def _card_summary(self, r: Any) -> Dict[str, Any]:
        col, card = self._col(), r.card
        self.shown.setdefault(card.id, time.time())
        eases = [b[0] for b in r._answerButtonList()]
        v3 = getattr(r, "_v3", None)
        if v3 is not None:
            states = v3.states if hasattr(v3, "states") else v3.next_states
            labels = list(col.sched.describe_next_states(states))
            intervals = {e: (labels[e - 1] if e - 1 < len(labels) else None) for e in eases}
        else:
            intervals = {e: col.sched.nextIvlStr(card, e, True) for e in eases}
        try:
            note_type = card.note_type()["name"]
        except Exception:
            note_type = None
        return {
            "card_id": card.id,
            "note_id": card.nid,
            "fields": self._field_names(card),
            "deck": col.decks.name(card.odid or card.did),
            "note_type": note_type,
            "front": html_to_text(card.question()),
            "back": html_to_text(split_back(card.answer())),
            "buttons": {"%d %s" % (e, EASE_NAMES.get(e, "?")): _ISOLATE.sub("", intervals[e] or "") for e in eases},
        }

    @staticmethod
    def _field_names(card: Any) -> List[str]:
        try:
            return [f["name"] for f in card.note_type()["flds"]]
        except Exception:
            return []

    def _current(self) -> Optional[Dict[str, Any]]:
        r = self._reviewer()
        return self._card_summary(r) if r else None

    def _next_card(self, previous_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        # Anki answers and loads the next card asynchronously; poll briefly from the server thread.
        card = None
        for _ in range(30):
            card = self.on_main(self._current)
            if card is None or card["card_id"] != previous_id:
                return card
            time.sleep(0.1)
        return card

    # ---- tools (called from the HTTP thread)
    def tool_list_decks(self, only_due: bool = True) -> Dict[str, Any]:
        def work() -> List[Dict[str, Any]]:
            col, out = self._col(), []

            def walk(node: Any) -> None:
                for child in node.children:
                    d = {"deck": col.decks.name(child.deck_id), "new": child.new_count,
                         "learning": child.learn_count, "review": child.review_count}
                    if not only_due or d["new"] + d["learning"] + d["review"] > 0:
                        out.append(d)
                    walk(child)

            walk(col.sched.deck_due_tree())
            return sorted(out, key=lambda d: d["deck"])

        return {"decks": self.on_main(work)}

    def tool_start_review(self, deck: str) -> Dict[str, Any]:
        def work() -> Dict[str, Any]:
            col = self._col()
            names = [d.name for d in col.decks.all_names_and_ids()]
            name = deck
            if name not in names:
                matches = [n for n in names if deck.lower() in n.lower()]
                if len(matches) != 1:
                    return {"error": "Deck not found", "candidates": matches[:15]}
                name = matches[0]
            col.decks.select(col.decks.id_for_name(name))
            self.mw.moveToState("review")
            return {"deck": name}

        res = self.on_main(work)
        if "error" in res:
            return res
        card = self._next_card()
        if card is None:
            return {"deck": res["deck"], "done": True, "message": "Nothing else is due in this deck today."}
        return {"deck": res["deck"], "card": card}

    def tool_get_current_card(self) -> Dict[str, Any]:
        card = self.on_main(self._current)
        if card is None:
            return {"active": False, "message": "No review is active. Call start_review first."}
        return {"active": True, "card": card}

    def tool_rate_card(self, ease: int, card_id: Optional[int] = None) -> Dict[str, Any]:
        ease = int(ease)
        if ease not in EASE_NAMES:
            return {"error": "ease must be 1, 2, 3 or 4"}

        def work() -> Dict[str, Any]:
            r = self._reviewer()
            if not r:
                return {"error": "No review is active."}
            summary = self._card_summary(r)
            if card_id is not None and r.card.id != int(card_id):
                target = self._displaced(int(card_id))
                if not target:
                    return {"error": "The current card is not the one given.", "current_card": summary}
                self._notify(self._answer(*target, ease, displaced=True))
                return {"rated": {"card_id": int(card_id), "ease": ease, "label": EASE_NAMES[ease]},
                        "_prev": int(card_id)}
            if ease not in [b[0] for b in r._answerButtonList()]:
                return {"error": "Button %d is not available for this card." % ease, "buttons": summary["buttons"]}
            if r.state == "question":
                r._showAnswer()
            r._answerCard(ease)
            self.shown.pop(summary["card_id"], None)
            return {"rated": {"card_id": r.card.id if r.card else summary["card_id"], "ease": ease,
                              "label": EASE_NAMES[ease]}, "_prev": summary["card_id"]}

        res = self.on_main(work)
        if "error" in res:
            return res
        prev = res.pop("_prev")
        res["rated"]["card_id"] = prev
        nxt = self._next_card(prev)
        if nxt is None:
            res.update(done=True, message="Done – nothing else is due in this deck today.")
        else:
            res["next_card"] = nxt
        return res

    def _wait_for_new_card(self, before_id: Optional[int]) -> Optional[Dict[str, Any]]:
        """After an Anki operation (undo, suspend, bury) the reviewer reloads asynchronously, and only
        refreshes while its window has focus. Anki is usually in the background here, so trigger the
        refresh ourselves and wait until the card changes."""
        def refreshed() -> Optional[Dict[str, Any]]:
            r = self.mw.reviewer
            if self.mw.state == "review" and r and hasattr(r, "refresh_if_needed"):
                r.refresh_if_needed()
            return self._current()

        card = None
        for _ in range(30):
            card = self.on_main(refreshed)
            if card is None or card["card_id"] != before_id:
                break
            time.sleep(0.1)
        return card

    def _hide_current(self, kind: str, card_id: Optional[int], whole_note: bool) -> Dict[str, Any]:
        """kind is 'suspend' or 'bury'; uses the reviewer's own commands (same as Anki's buttons)."""
        def work() -> Dict[str, Any]:
            r = self._reviewer()
            if not r:
                return {"error": "No review is active."}
            summary = self._card_summary(r)
            if card_id is not None and r.card.id != int(card_id):
                target = self._displaced(int(card_id))
                if not target:
                    return {"error": "The current card is not the one given.", "current_card": summary}
                card, sched = target[0], self._col().sched
                if kind == "suspend":
                    out = sched.suspend_notes([card.nid]) if whole_note else sched.suspend_cards([card.id])
                else:
                    out = sched.bury_notes([card.nid]) if whole_note else sched.bury_cards([card.id], manual=True)
                self._notify(out)
                return {"card_id": card.id, "front": html_to_text(card.question())}
            fn = getattr(r, "%s_current_%s" % (kind, "note" if whole_note else "card"), None)
            if fn is None:
                return {"error": "This Anki version cannot %s cards from the review screen." % kind}
            fn()
            return {"card_id": summary["card_id"], "front": summary["front"]}

        res = self.on_main(work)
        if "error" in res:
            return res
        done = "suspended" if kind == "suspend" else "buried"
        out: Dict[str, Any] = {done: {"card_id": res["card_id"], "front": res["front"],
                                      "scope": "whole note" if whole_note else "card"}}
        nxt = self._wait_for_new_card(res["card_id"])
        if nxt is None:
            out.update(done=True, message="Nothing else is due in this deck today.")
        else:
            out["next_card"] = nxt
        return out

    def tool_suspend_card(self, card_id: Optional[int] = None, whole_note: bool = False) -> Dict[str, Any]:
        return self._hide_current("suspend", card_id, bool(whole_note))

    def tool_bury_card(self, card_id: Optional[int] = None, whole_note: bool = False) -> Dict[str, Any]:
        return self._hide_current("bury", card_id, bool(whole_note))

    def tool_search_cards(self, query: str, deck: Optional[str] = None, limit: int = 10) -> Dict[str, Any]:
        limit = max(1, min(int(limit or 10), 50))

        def work() -> Dict[str, Any]:
            col = self._col()
            q = (query or "").strip()
            if deck:
                names = [d.name for d in col.decks.all_names_and_ids()]
                exact = [n for n in names if n.lower() == deck.lower()]
                pattern = exact[0] if exact else "*%s*" % deck  # partial name: wildcard
                q = 'deck:"%s" (%s)' % (pattern.replace('"', '\\"'), q or "*")
            if not q:
                return {"error": "query is empty"}
            try:
                ids = list(col.find_cards(q))
            except Exception as e:
                return {"error": "Invalid search: %s" % _ISOLATE.sub("", str(e))}
            status = {-1: "suspended", -2: "buried", -3: "buried", 0: "new"}
            cards = []
            for cid in ids[:limit]:
                c = col.get_card(cid)
                cards.append({
                    "card_id": c.id,
                    "note_id": c.nid,
                    "deck": col.decks.name(c.odid or c.did),
                    "front": html_to_text(c.question())[:500],
                    "back": html_to_text(split_back(c.answer()))[:500],
                    "status": status.get(c.queue, "learning" if c.queue in (1, 3) else "review"),
                })
            return {"query": q, "total": len(ids), "shown": len(cards), "cards": cards}

        return self.on_main(work, timeout=30)

    def tool_edit_card(self, card_id: int, new_text: str, field: Optional[str] = None) -> Dict[str, Any]:
        def work() -> Dict[str, Any]:
            col = self._col()
            try:
                card = col.get_card(int(card_id))
                note = card.note()
            except Exception:
                return {"error": "No card with this card_id."}
            names = list(note.keys())
            name = field if field is not None else names[0]
            if name not in names:
                match = [n for n in names if n.lower() == str(name).lower()]
                if not match:
                    return {"error": "Unknown field.", "fields": names}
                name = match[0]
            old = note[name]
            if re.search(r"<\s*img|\[sound:", old, re.I):
                return {"error": "This field contains an image or audio, which plain text would remove. "
                                 "Edit it in Anki instead.", "field": name}
            text = (new_text or "").replace("\r\n", "\n")
            note[name] = "<br>".join(html.escape(line, quote=False) for line in text.split("\n"))
            col.update_note(note)  # creates an undo entry ("Update Note")
            if hasattr(self.mw, "update_undo_actions"):
                self.mw.update_undo_actions()
            r = self._reviewer()
            if r and r.card.nid == note.id:
                r._redraw_current_card()
            return {"edited": {"card_id": card.id, "field": name, "old": html_to_text(old),
                               "new": html_to_text(note[name])}}

        return self.on_main(work)

    def tool_undo_last_rating(self) -> Dict[str, Any]:
        def work() -> Optional[int]:
            before = self._reviewer()
            if hasattr(self.mw, "undo"):
                self.mw.undo()
            else:
                self.mw.onUndo()
            return before.card.id if before else None

        before_id = self.on_main(work)
        # Undoing a suspend/bury that ended the review leaves Anki on the deck overview: reopen the
        # reviewer. Outside a review (e.g. undoing an edit from the deck list) leave Anki where it is.
        if before_id is None and self.on_main(lambda: self.mw.state) == "overview":
            self.on_main(lambda: self.mw.moveToState("review"))
        return {"undone": True, "card": self._wait_for_new_card(before_id)}

    # ---------------------------------------------------------------- collection tools (1.3.0)

    def _notify(self, changes: Any) -> None:
        """Tell Anki's screens (deck list, reviewer, browser) about a change made outside an operation,
        and refresh the reviewer even though Anki's window is usually not focused."""
        try:
            from aqt import gui_hooks
            gui_hooks.operation_did_execute(getattr(changes, "changes", changes), None)
        except Exception:
            pass
        if hasattr(self.mw, "update_undo_actions"):
            self.mw.update_undo_actions()
        r = self.mw.reviewer
        if self.mw.state == "review" and r and hasattr(r, "refresh_if_needed"):
            r.refresh_if_needed()

    def _deck_id(self, name: str) -> Optional[int]:
        col = self._col()
        for d in col.decks.all_names_and_ids():
            if d.name == name or d.name.lower() == (name or "").lower():
                return d.id
        return None

    def _notetype(self, name: str) -> Optional[dict]:
        col = self._col()
        for m in col.models.all_names_and_ids():
            if m.name == name or m.name.lower() == (name or "").lower():
                return col.models.get(m.id)
        return None

    @staticmethod
    def _ids(value: Any) -> List[int]:
        if value is None:
            return []
        if isinstance(value, (int, str)):
            value = [value]
        return [int(v) for v in value]

    @staticmethod
    def _tag_string(tags: Any) -> str:
        if isinstance(tags, str):
            tags = tags.replace(",", " ").split()
        return " ".join(str(t).strip().replace(" ", "_") for t in (tags or []) if str(t).strip())

    def _status(self, card: Any) -> str:
        return {-1: "suspended", -2: "buried", -3: "buried", 0: "new", 1: "learning", 3: "learning"}.get(
            card.queue, "review")

    def _add_one(self, spec: Dict[str, Any], default_deck: Optional[str] = None,
                 default_type: Optional[str] = None) -> Dict[str, Any]:
        """Main thread. spec: deck, note_type, fields {name: text}, tags."""
        from anki.notes import NoteFieldsCheckResult
        col = self._col()
        deck = spec.get("deck") or default_deck
        type_name = spec.get("note_type") or default_type
        fields = spec.get("fields") or {}
        if not deck or not type_name or not fields:
            return {"status": "error", "error": "deck, note_type and fields are required"}
        did = self._deck_id(deck)
        if did is None:
            return {"status": "error", "error": "Deck '%s' does not exist (create it with create_deck)." % deck}
        model = self._notetype(type_name)
        if model is None:
            return {"status": "error", "error": "Unknown note type '%s'." % type_name,
                    "note_types": [m.name for m in col.models.all_names_and_ids()]}
        note = col.new_note(model)
        names = list(note.keys())
        for key, value in fields.items():
            match = [n for n in names if n == key] or [n for n in names if n.lower() == str(key).lower()]
            if not match:
                return {"status": "error", "error": "Unknown field '%s'." % key, "fields": names}
            note[match[0]] = str(value).replace("\r\n", "\n").replace("\n", "<br>")
        tags = self._tag_string(spec.get("tags"))
        if tags:
            note.tags = tags.split()
        state = note.fields_check()
        if state == NoteFieldsCheckResult.DUPLICATE:
            existing: List[int] = []
            try:
                from anki.collection import SearchNode
                node = SearchNode(dupe=SearchNode.Dupe(notetype_id=model["id"], first_field=note.fields[0]))
                existing = list(col.find_notes(col.build_search_string(node)))[:5]
            except Exception:
                pass
            return {"status": "duplicate", "message": "A note with the same first field already exists; "
                    "not added.", "existing_note_ids": existing, "first_field": html_to_text(note.fields[0])}
        problems = {NoteFieldsCheckResult.EMPTY: "The first field is empty.",
                    NoteFieldsCheckResult.MISSING_CLOZE: "Cloze note without a {{c1::...}} deletion.",
                    NoteFieldsCheckResult.NOTETYPE_NOT_CLOZE: "Cloze deletions used in a non-cloze note type."}
        if state in problems:
            return {"status": "error", "error": problems[state]}
        changes = col.add_note(note, did)
        self._notify(changes)
        return {"status": "added", "note_id": note.id, "card_ids": [c.id for c in note.cards()],
                "deck": col.decks.name(did), "note_type": model["name"]}

    def tool_add_note(self, deck: str, note_type: str, fields: Dict[str, str], tags: Any = None) -> Dict[str, Any]:
        res = self.on_main(lambda: self._add_one(
            {"deck": deck, "note_type": note_type, "fields": fields, "tags": tags}))
        return res

    def tool_add_notes(self, notes: List[Dict[str, Any]], deck: Optional[str] = None,
                       note_type: Optional[str] = None) -> Dict[str, Any]:
        if not isinstance(notes, list) or not notes:
            return {"error": "notes must be a non-empty list"}
        if len(notes) > 100:
            return {"error": "At most 100 notes per call."}

        def work() -> Dict[str, Any]:
            results = []
            for i, spec in enumerate(notes):
                try:
                    r = self._add_one(spec if isinstance(spec, dict) else {}, deck, note_type)
                except Exception as e:
                    r = {"status": "error", "error": str(e)}
                results.append({"index": i, **r})
            count = {s: sum(1 for r in results if r["status"] == s) for s in ("added", "duplicate", "error")}
            return {"summary": count, "results": results}

        return self.on_main(work, timeout=60)

    def tool_get_note_types(self) -> Dict[str, Any]:
        def work() -> List[Dict[str, Any]]:
            col = self._col()
            out = []
            for m in col.models.all_names_and_ids():
                model = col.models.get(m.id)
                out.append({"name": model["name"], "fields": [f["name"] for f in model["flds"]],
                            "cloze": model.get("type") == 1})
            return out

        return {"note_types": self.on_main(work)}

    def tool_create_deck(self, name: str) -> Dict[str, Any]:
        def work() -> Dict[str, Any]:
            col = self._col()
            clean = "::".join(p.strip() for p in (name or "").split("::"))
            if not clean or any(not p for p in clean.split("::")):
                return {"error": "Invalid deck name."}
            existing = self._deck_id(clean)
            if existing is not None:
                return {"status": "exists", "deck": col.decks.name(existing), "deck_id": existing}
            out = col.decks.add_normal_deck_with_name(clean)
            self._notify(out)
            return {"status": "created", "deck": clean, "deck_id": out.id}

        return self.on_main(work)

    def tool_get_note(self, note_id: Optional[int] = None, card_id: Optional[int] = None) -> Dict[str, Any]:
        def work() -> Dict[str, Any]:
            col = self._col()
            try:
                note = col.get_card(int(card_id)).note() if note_id is None and card_id is not None \
                    else col.get_note(int(note_id))
            except Exception:
                return {"error": "Note not found (give note_id or card_id)."}
            cards = [{"card_id": c.id, "deck": col.decks.name(c.odid or c.did), "status": self._status(c)}
                     for c in note.cards()]
            return {"note_id": note.id, "note_type": note.note_type()["name"], "tags": note.tags,
                    "fields": {k: html_to_text(v) for k, v in note.items()},
                    "fields_html": dict(note.items()), "cards": cards}

        return self.on_main(work)

    def tool_move_cards(self, card_ids: Any, deck: str) -> Dict[str, Any]:
        ids = self._ids(card_ids)
        if not ids:
            return {"error": "card_ids is empty"}

        def work() -> Dict[str, Any]:
            did = self._deck_id(deck)
            if did is None:
                return {"error": "Deck '%s' does not exist (create it with create_deck)." % deck}
            out = self._col().set_deck(ids, did)
            self._notify(out)
            return {"moved": out.count, "deck": self._col().decks.name(did)}

        return self.on_main(work)

    def _tags(self, note_ids: Any, tags: Any, add: bool) -> Dict[str, Any]:
        ids, tag_str = self._ids(note_ids), self._tag_string(tags)
        if not ids or not tag_str:
            return {"error": "note_ids and tags are required"}

        def work() -> Dict[str, Any]:
            col = self._col()
            out = col.tags.bulk_add(ids, tag_str) if add else col.tags.bulk_remove(ids, tag_str)
            self._notify(out)
            return {"notes_changed": out.count, ("added" if add else "removed"): tag_str.split()}

        return self.on_main(work)

    def tool_add_tags(self, note_ids: Any, tags: Any) -> Dict[str, Any]:
        return self._tags(note_ids, tags, True)

    def tool_remove_tags(self, note_ids: Any, tags: Any) -> Dict[str, Any]:
        return self._tags(note_ids, tags, False)

    def tool_unsuspend_card(self, card_ids: Any) -> Dict[str, Any]:
        ids = self._ids(card_ids)
        if not ids:
            return {"error": "card_ids is empty"}

        def work() -> Dict[str, Any]:
            col = self._col()
            cards = [col.get_card(i) for i in ids]
            suspended = [c.id for c in cards if c.queue == -1]
            if suspended:
                self._notify(col.sched.unsuspend_cards(suspended))
            return {"unsuspended": suspended, "were_not_suspended": [c.id for c in cards if c.id not in suspended]}

        return self.on_main(work)

    def tool_delete_notes(self, note_ids: Any, confirm: bool = False) -> Dict[str, Any]:
        ids = self._ids(note_ids)
        if not ids:
            return {"error": "note_ids is empty"}
        if confirm is not True:
            return {"error": "Not deleted. Tell the user which notes would be deleted, get an explicit yes, "
                             "then call again with confirm: true."}

        def work() -> Dict[str, Any]:
            col = self._col()
            found = []
            for nid in ids:
                try:
                    note = col.get_note(nid)
                    found.append({"note_id": nid, "first_field": html_to_text(note.fields[0])[:100]})
                except Exception:
                    pass
            if not found:
                return {"error": "None of these notes exist."}
            out = col.remove_notes([f["note_id"] for f in found])
            self._notify(out)
            return {"deleted_cards": out.count, "deleted_notes": found,
                    "not_found": [i for i in ids if i not in {f["note_id"] for f in found}],
                    "undo": "undo_last_rating restores them"}

        return self.on_main(work)

    def tool_sync(self) -> Dict[str, Any]:
        done = threading.Event()

        def start() -> Optional[str]:
            if not self.mw.pm.sync_auth():
                return "Anki is not logged in to AnkiWeb on this computer."
            if hasattr(self.mw, "media_syncer") and self.mw.media_syncer.is_syncing():
                return "A sync is already running."
            self.mw._sync_collection_and_media(done.set)
            return None

        err = self.on_main(start)
        if err:
            return {"error": err}
        if not done.wait(180):
            return {"status": "still running", "message": "The sync is taking long; check Anki on the computer."}
        return {"status": "synced"}

    def tool_card_info(self, card_id: int) -> Dict[str, Any]:
        def work() -> Dict[str, Any]:
            col = self._col()
            try:
                card = col.get_card(int(card_id))
            except Exception:
                return {"error": "No card with this card_id."}
            out: Dict[str, Any] = {
                "card_id": card.id, "note_id": card.nid, "deck": col.decks.name(card.odid or card.did),
                "front": html_to_text(card.question())[:300], "status": self._status(card),
                "interval_days": card.ivl if card.ivl > 0 else 0, "reviews": card.reps, "lapses": card.lapses,
            }
            try:
                st = col.card_stats_data(card.id)
                day = lambda ts: time.strftime("%Y-%m-%d", time.localtime(ts))
                if st.HasField("due_date"):
                    out["due"] = day(st.due_date)
                elif st.HasField("due_position"):
                    out["due"] = "new card, position %d" % st.due_position
                out["added"] = day(st.added)
                if st.HasField("latest_review"):
                    out["last_review"] = day(st.latest_review)
                if st.HasField("ease") and st.ease:
                    out["ease_percent"] = round(st.ease / 10)
                if st.HasField("fsrs_retrievability"):
                    out["retrievability_percent"] = round(st.fsrs_retrievability * 100)
                out["card_type"] = st.card_type
            except Exception:
                pass
            return out

        return self.on_main(work)

    @staticmethod
    def _clock(ms: int) -> str:  # with the UTC offset: the cloud version's clock is not the user's
        return datetime.fromtimestamp(ms // 1000).astimezone().isoformat()

    @staticmethod
    def _minutes(rows: List[Any]) -> float:
        return round(sum(r[3] for r in rows) / 60000, 1)

    @staticmethod
    def _with_study_time(rows: List[Any], starts: List[int], break_ms: int) -> List[Any]:
        """Replace the answer time of revlog rows (id, cid, ease, time, deck), oldest first, by the study time:
        the whole gap since the previous review of the same study day. After a break (a gap longer than
        break_ms) and for the first review of a day, only the answer time counts. Needs the rows of all decks."""
        out, previous, previous_day = [], 0, None
        for at, cid, ease, ms, did in rows:
            day, gap = bisect_right(starts, at), at - previous
            out.append((at, cid, ease, gap if day == previous_day and gap <= break_ms else ms, did))
            previous, previous_day = at, day
        return out

    def _sessions(self, rows: List[Any], break_ms: int) -> List[Dict[str, Any]]:
        """Blocks of reviews without a break. A block starts when its first card's study time starts."""
        blocks: List[List[Any]] = []
        for r in rows:
            if blocks and r[0] - blocks[-1][-1][0] <= break_ms:
                blocks[-1].append(r)
            else:
                blocks.append([r])
        return [{"start": self._clock(b[0][0] - b[0][3]), "end": self._clock(b[-1][0]),
                 "study_minutes": self._minutes(b), "reviews": len(b)} for b in blocks]

    def _review_totals(self, rows: List[Any]) -> Dict[str, Any]:
        """Totals of rows from _with_study_time, oldest first. row[0] = when the card was rated (ms)."""
        return {
            "reviews": len(rows),
            "cards": len({r[1] for r in rows}),
            "study_minutes": self._minutes(rows),
            "ratings": {name: sum(1 for r in rows if r[2] == ease) for ease, name in EASE_NAMES.items()},
            "first_review": self._clock(rows[0][0]) if rows else None,
            "last_review": self._clock(rows[-1][0]) if rows else None,
        }

    def tool_get_study_stats(self, deck: Optional[str] = None, days: int = 1,
                             break_minutes: int = 5) -> Dict[str, Any]:
        try:
            n = self._as_int(days, 1, 365)
        except ValueError as e:
            return {"error": "days: %s" % e}
        try:
            break_ms = self._as_int(break_minutes, 1, 60) * 60000
        except ValueError as e:
            return {"error": "break_minutes: %s" % e}

        def work() -> Dict[str, Any]:
            col = self._col()
            name, wanted = "all decks", None
            if deck:
                did = self._deck_id(deck)
                if did is None:
                    matches = [d.name for d in col.decks.all_names_and_ids() if deck.lower() in d.name.lower()]
                    if len(matches) != 1:
                        return {"error": "Deck not found", "candidates": matches[:15]}
                    did = self._deck_id(matches[0])
                if col.decks.get(did).get("dyn"):
                    return {"error": "This is a filtered deck; its reviews count towards the cards' original decks."}
                name, wanted = col.decks.name(did), set(col.decks.deck_and_child_ids(did))

            # starts[i] = beginning of study day i (oldest first); the last entry is the end of today.
            # Counted back in local time, so that a day still begins at Anki's hour across a clock change.
            cutoff = datetime.fromtimestamp(col.sched.day_cutoff)
            starts = [int((cutoff - timedelta(days=i)).timestamp() * 1000) for i in range(n, -1, -1)]
            # ease 0 = rescheduled by hand. Deleted cards have no row in cards, so their deck is null.
            rows = col.db.all(
                "select r.id, r.cid, r.ease, r.time, case when c.odid then c.odid else c.did end "
                "from revlog r left join cards c on c.id = r.cid "
                "where r.id >= ? and r.id < ? and r.ease between 1 and 4 order by r.id", starts[0], starts[-1])
            # Before the deck filter: changing decks is not a break, and the decks add up to the total.
            rows = self._with_study_time(rows, starts, break_ms)
            if wanted is not None:
                rows = [r for r in rows if r[4] in wanted]

            by_deck: Dict[Any, List[Any]] = {}
            by_day: Dict[int, List[Any]] = {}
            for r in rows:
                by_deck.setdefault(r[4], []).append(r)
                by_day.setdefault(bisect_right(starts, r[0]) - 1, []).append(r)
            out: Dict[str, Any] = {"deck": name, "days": n, "total": self._review_totals(rows)}
            out["by_deck"] = sorted(
                ({"deck": "(deleted cards)" if d is None else col.decks.name(d), "reviews": len(rs),
                  "study_minutes": self._minutes(rs)} for d, rs in by_deck.items()),
                key=lambda d: d["deck"])
            if n == 1:
                out["sessions"] = self._sessions(rows, break_ms)
            else:
                out["by_day"] = [{"date": (cutoff - timedelta(days=n - i)).date().isoformat(),
                                  **self._review_totals(by_day[i])} for i in sorted(by_day)]
            return out

        return self.on_main(work, timeout=30)

    # ---------------------------------------------------------------- study settings (1.5.0)

    # Global preferences (Anki: Tools → Preferences, plus the collection-wide FSRS switch).
    # name: (getter(prefs, col), setter(prefs, col, value), check(value) -> normalized value)
    PREF_HELP = {
        "next_day_starts_at_hour": "hour 0-23 when a new study day begins",
        "learn_ahead_limit_minutes": "show learning cards this many minutes early when nothing else is due",
        "timebox_minutes": "break reminder after this many minutes (0 = off)",
        "show_remaining_due_counts": "show the due counts during review",
        "show_intervals_on_buttons": "show the next interval above the answer buttons",
        "load_balancer": "spread reviews evenly over days",
        "fsrs": "use the FSRS scheduler (collection-wide; default parameters until optimized in Anki)",
    }
    DECK_HELP = {
        "new_cards_per_day": "new cards per day",
        "maximum_reviews_per_day": "maximum reviews per day",
        "learning_steps": "learning steps, e.g. ['1m', '10m', '1d']",
        "relearning_steps": "relearning steps after a lapse, e.g. ['10m']",
        "graduating_interval_days": "interval after the last learning step (Good)",
        "easy_interval_days": "interval when pressing Easy on a new card",
        "maximum_interval_days": "longest interval allowed",
        "desired_retention": "FSRS target recall probability, 0.70-0.99",
        "new_cards_order": "'mixed', 'after_reviews' or 'before_reviews'",
        "bury_new_siblings": "bury new siblings until the next day",
        "bury_review_siblings": "bury review siblings until the next day",
        "bury_interday_learning_siblings": "bury interday learning siblings",
        "leech_threshold": "lapses before a card is a leech",
        "leech_action": "'suspend' or 'tag_only'",
    }
    _MIX = {0: "mixed", 1: "after_reviews", 2: "before_reviews"}

    @staticmethod
    def _anki_version() -> Optional[str]:
        try:
            from anki.buildinfo import version
            return version
        except Exception:
            return None

    @staticmethod
    def _as_int(v: Any, lo: int, hi: int) -> int:
        if isinstance(v, bool) or not isinstance(v, (int, float, str)):
            raise ValueError("expected a number")
        n = int(float(v))
        if not lo <= n <= hi:
            raise ValueError("must be between %d and %d" % (lo, hi))
        return n

    @staticmethod
    def _as_bool(v: Any) -> bool:
        if isinstance(v, bool):
            return v
        if str(v).lower() in ("true", "on", "yes", "1"):
            return True
        if str(v).lower() in ("false", "off", "no", "0"):
            return False
        raise ValueError("expected true or false")

    @staticmethod
    def _steps_in(v: Any) -> List[float]:
        """['1m', '10m', '1d'] or '1m 10m' or [1, 10] (minutes) -> minutes."""
        items = v.replace(",", " ").split() if isinstance(v, str) else list(v or [])
        units = {"s": 1 / 60, "m": 1, "h": 60, "d": 1440}
        out = []
        for it in items:
            s = str(it).strip().lower()
            mult = units.get(s[-1:], None)
            num = float(s[:-1] if mult else s)
            out.append(round(num * (mult or 1), 4))
        if any(x <= 0 for x in out):
            raise ValueError("steps must be positive")
        return out

    @staticmethod
    def _steps_out(minutes: List[float]) -> List[str]:
        def one(m: float) -> str:
            for unit, size in (("d", 1440), ("h", 60), ("m", 1)):
                if m >= size and abs(m / size - round(m / size)) < 1e-9:
                    return "%d%s" % (round(m / size), unit)
            return "%gs" % (m * 60)
        return [one(float(m)) for m in minutes]

    def _prefs_dict(self) -> Dict[str, Any]:
        col = self._col()
        p = col.get_preferences()
        return {
            "next_day_starts_at_hour": p.scheduling.rollover,
            "learn_ahead_limit_minutes": p.scheduling.learn_ahead_secs // 60,
            "timebox_minutes": p.reviewing.time_limit_secs // 60,
            "show_remaining_due_counts": p.reviewing.show_remaining_due_counts,
            "show_intervals_on_buttons": p.reviewing.show_intervals_on_buttons,
            "load_balancer": p.reviewing.load_balancer_enabled,
            "fsrs": bool(col.get_config("fsrs", False)),
        }

    def _deck_dict(self, conf: dict) -> Dict[str, Any]:
        return {
            "new_cards_per_day": conf["new"]["perDay"],
            "maximum_reviews_per_day": conf["rev"]["perDay"],
            "learning_steps": self._steps_out(conf["new"]["delays"]),
            "relearning_steps": self._steps_out(conf["lapse"]["delays"]),
            "graduating_interval_days": conf["new"]["ints"][0],
            "easy_interval_days": conf["new"]["ints"][1],
            "maximum_interval_days": conf["rev"]["maxIvl"],
            "desired_retention": conf.get("desiredRetention"),
            "new_cards_order": self._MIX.get(conf.get("newMix", 0), "mixed"),
            "bury_new_siblings": conf["new"].get("bury", False),
            "bury_review_siblings": conf["rev"].get("bury", False),
            "bury_interday_learning_siblings": conf.get("buryInterdayLearning", False),
            "leech_threshold": conf["lapse"]["leechFails"],
            "leech_action": "suspend" if conf["lapse"]["leechAction"] == 0 else "tag_only",
        }

    def _preset_for(self, deck: str) -> Tuple[Optional[int], Optional[dict], Optional[str]]:
        col = self._col()
        did = self._deck_id(deck)
        if did is None:
            matches = [d.name for d in col.decks.all_names_and_ids() if deck.lower() in d.name.lower()]
            if len(matches) != 1:
                return None, None, "Deck not found" + (": candidates %s" % matches[:10] if matches else "")
            did = self._deck_id(matches[0])
        d = col.decks.get(did)
        if d.get("dyn"):
            return None, None, "This is a filtered deck; it has no study options."
        return did, col.decks.config_dict_for_deck_id(did), None

    def _sharing(self, conf: dict, did: int) -> Dict[str, Any]:
        """Other decks using the same preset: a count plus top-level names (subdecks folded in), short
        enough to read out in voice chat."""
        col = self._col()
        names = [col.decks.name(i) for i in col.decks.decks_using_config(conf) if i != did]
        return {"count": len(names), "top_level_decks": sorted({n.split("::")[0] for n in names})}

    def tool_get_study_settings(self, deck: Optional[str] = None) -> Dict[str, Any]:
        def work() -> Dict[str, Any]:
            out: Dict[str, Any] = {"anki_version": self._anki_version(), "preferences": self._prefs_dict()}
            if deck:
                did, conf, err = self._preset_for(deck)
                if err:
                    out["deck_error"] = err
                else:
                    out["deck"] = self._col().decks.name(did)
                    out["preset"] = conf["name"]
                    out["preset_also_used_by"] = self._sharing(conf, did)
                    out["deck_options"] = self._deck_dict(conf)
            return out

        return self.on_main(work)

    def tool_set_preferences(self, settings: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(settings, dict) or not settings:
            return {"error": "settings must be an object, e.g. {\"timebox_minutes\": 20}",
                    "available": self.PREF_HELP}
        unknown = [k for k in settings if k not in self.PREF_HELP]
        if unknown:
            return {"error": "Unknown setting(s): %s" % ", ".join(unknown), "available": self.PREF_HELP}

        def work() -> Dict[str, Any]:
            col = self._col()
            before = self._prefs_dict()
            p = col.get_preferences()
            try:
                for k, v in settings.items():
                    if k == "next_day_starts_at_hour":
                        p.scheduling.rollover = self._as_int(v, 0, 23)
                    elif k == "learn_ahead_limit_minutes":
                        p.scheduling.learn_ahead_secs = self._as_int(v, 0, 1440) * 60
                    elif k == "timebox_minutes":
                        p.reviewing.time_limit_secs = self._as_int(v, 0, 1440) * 60
                    elif k == "show_remaining_due_counts":
                        p.reviewing.show_remaining_due_counts = self._as_bool(v)
                    elif k == "show_intervals_on_buttons":
                        p.reviewing.show_intervals_on_buttons = self._as_bool(v)
                    elif k == "load_balancer":
                        p.reviewing.load_balancer_enabled = self._as_bool(v)
                    elif k == "fsrs":
                        self._as_bool(v)
            except ValueError as e:
                return {"error": "%s: %s" % (k, e)}
            changes = col.set_preferences(p)
            if "fsrs" in settings:
                changes = col.set_config("fsrs", self._as_bool(settings["fsrs"]), undoable=True)
            self._notify(changes)
            after = self._prefs_dict()
            return {"changed": {k: {"from": before[k], "to": after[k]} for k in settings}}

        return self.on_main(work)

    def tool_set_deck_options(self, deck: str, settings: Dict[str, Any], only_this_deck: bool = False) -> Dict[str, Any]:
        if not isinstance(settings, dict) or not settings:
            return {"error": "settings must be an object, e.g. {\"new_cards_per_day\": 10}",
                    "available": self.DECK_HELP}
        unknown = [k for k in settings if k not in self.DECK_HELP]
        if unknown:
            return {"error": "Unknown option(s): %s" % ", ".join(unknown), "available": self.DECK_HELP}

        def work() -> Dict[str, Any]:
            col = self._col()
            did, conf, err = self._preset_for(deck)
            if err:
                return {"error": err}
            before = self._deck_dict(conf)
            others = self._sharing(conf, did)
            new_preset = None
            if only_this_deck and others["count"]:  # give this deck its own copy of the preset
                name = col.decks.name(did)
                new_id = col.decks.add_config_returning_id(name, clone_from=conf)
                col.decks.set_config_id_for_deck_dict(col.decks.get(did), new_id)
                conf, new_preset = col.decks.get_config(new_id), name
            mix = {v: k for k, v in self._MIX.items()}
            try:
                for k, v in settings.items():
                    if k == "new_cards_per_day":
                        conf["new"]["perDay"] = self._as_int(v, 0, 9999)
                    elif k == "maximum_reviews_per_day":
                        conf["rev"]["perDay"] = self._as_int(v, 0, 99999)
                    elif k == "learning_steps":
                        conf["new"]["delays"] = self._steps_in(v)
                    elif k == "relearning_steps":
                        conf["lapse"]["delays"] = self._steps_in(v)
                    elif k == "graduating_interval_days":
                        conf["new"]["ints"][0] = self._as_int(v, 1, 36500)
                    elif k == "easy_interval_days":
                        conf["new"]["ints"][1] = self._as_int(v, 1, 36500)
                    elif k == "maximum_interval_days":
                        conf["rev"]["maxIvl"] = self._as_int(v, 1, 36500)
                    elif k == "desired_retention":
                        r = float(v)
                        if not 0.7 <= r <= 0.99:
                            raise ValueError("must be between 0.70 and 0.99")
                        conf["desiredRetention"] = r
                    elif k == "new_cards_order":
                        if v not in mix:
                            raise ValueError("use one of %s" % list(mix))
                        conf["newMix"] = mix[v]
                    elif k == "bury_new_siblings":
                        conf["new"]["bury"] = self._as_bool(v)
                    elif k == "bury_review_siblings":
                        conf["rev"]["bury"] = self._as_bool(v)
                    elif k == "bury_interday_learning_siblings":
                        conf["buryInterdayLearning"] = self._as_bool(v)
                    elif k == "leech_threshold":
                        conf["lapse"]["leechFails"] = self._as_int(v, 1, 99)
                    elif k == "leech_action":
                        if v not in ("suspend", "tag_only"):
                            raise ValueError("use 'suspend' or 'tag_only'")
                        conf["lapse"]["leechAction"] = 0 if v == "suspend" else 1
            except (ValueError, TypeError) as e:
                return {"error": "%s: %s" % (k, e)}
            if conf["new"]["ints"][1] < conf["new"]["ints"][0]:
                return {"error": "easy_interval_days must not be smaller than graduating_interval_days"}
            col.decks.update_config(conf)
            try:
                from anki.collection import OpChanges
                self._notify(OpChanges(deck_config=True, study_queues=True))
            except Exception:
                self._notify(None)
            after = self._deck_dict(conf)
            out: Dict[str, Any] = {"deck": col.decks.name(did), "preset": conf["name"],
                                   "changed": {k: {"from": before[k], "to": after[k]} for k in settings}}
            if new_preset:
                out["note"] = "This deck now has its own preset '%s'; other decks are unchanged." % new_preset
            elif others["count"]:
                out["also_affected_decks"] = others
            return out

        return self.on_main(work)

    def tool_end_review(self) -> Dict[str, str]:
        self.on_main(lambda: self.mw.moveToState("deckBrowser"))
        return {"status": "ended"}
