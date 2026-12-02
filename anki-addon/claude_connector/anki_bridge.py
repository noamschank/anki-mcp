"""Tool implementations that drive Anki's own reviewer. All Anki access runs on the main thread."""

from __future__ import annotations

import html
import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional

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

    def _card_summary(self, r: Any) -> Dict[str, Any]:
        col, card = self._col(), r.card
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
                return {"error": "The current card is not the one given.", "current_card": summary}
            if ease not in [b[0] for b in r._answerButtonList()]:
                return {"error": "Button %d is not available for this card." % ease, "buttons": summary["buttons"]}
            if r.state == "question":
                r._showAnswer()
            r._answerCard(ease)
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
                return {"error": "The current card is not the one given.", "current_card": summary}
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

    def tool_end_review(self) -> Dict[str, str]:
        self.on_main(lambda: self.mw.moveToState("deckBrowser"))
        return {"status": "ended"}
