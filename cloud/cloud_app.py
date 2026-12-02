"""Cloud version of the Claude Connector: runs on a small server (e.g. Fly.io) without Anki desktop.

It keeps its own copy of the collection, synced with AnkiWeb, so the user's computer can stay off.
The MCP/OAuth server and most tools are shared with the add-on (server.py, anki_bridge.py); only the
review flow (no Anki window here) and syncing are specific to this file.

Environment:
  DATA_DIR              where the collection and state live (a persistent volume), default ./data
  PORT                  listening port, default 8080
  PUBLIC_HOST           public host name, e.g. my-anki.fly.dev (requests for other hosts are refused)
  CONNECTOR_PASSPHRASE  passphrase for logging in from Claude (and for the AnkiWeb setup page)

Safety rule: this server never uploads a whole collection to AnkiWeb. If AnkiWeb asks for a full
sync, the server downloads; if AnkiWeb is empty, it does nothing and reports it.
"""

from __future__ import annotations

import html
import json
import os
import signal
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from anki.collection import Collection  # noqa: E402  (must come before other anki imports)
from anki.cards import Card  # noqa: E402
from anki.sync import SyncAuth  # noqa: E402

import anki_bridge  # noqa: E402
import server  # noqa: E402
from anki_bridge import EASE_NAMES, AnkiBridge, html_to_text, split_back  # noqa: E402

DATA_DIR = os.environ.get("DATA_DIR") or os.path.join(HERE, "data")
SYNC_DELAY = 10  # seconds after the last change before syncing in the background
STALE_AFTER = 60  # sync before starting a review if the last sync is older than this


def log(msg: str) -> None:
    print(time.strftime("%Y-%m-%d %H:%M:%S"), msg, flush=True)


class Settings:
    """Small JSON file with the AnkiWeb access key and the deck under review."""

    def __init__(self, path: str):
        self.path = path
        self.data: Dict[str, Any] = {}
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                self.data = json.load(f)

    def save(self) -> None:
        tmp = self.path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(self.data, f, indent=1)
        os.replace(tmp, self.path)


class CloudBridge(AnkiBridge):
    def __init__(self, data_dir: str):
        super().__init__(mw=None)
        os.makedirs(data_dir, exist_ok=True)
        self.lock = threading.RLock()
        self.settings = Settings(os.path.join(data_dir, "cloud.json"))
        self.col = Collection(os.path.join(data_dir, "collection.anki2"))
        self.dirty_since: Optional[float] = None
        self.last_sync = 0.0
        self.last_sync_result = "never synced"
        self.shown: Dict[int, float] = {}  # card_id -> when it was first returned (answer time)
        self.stopping = False
        threading.Thread(target=self._sync_loop, name="sync", daemon=True).start()

    # ---- AnkiBridge plumbing: one lock instead of Qt's main thread
    def on_main(self, fn, timeout: float = 20):
        with self.lock:
            return fn()

    def anki_ready(self) -> bool:
        return self.col is not None and self.col.db is not None

    def _col(self) -> Any:
        if self.col is None or self.col.db is None:
            raise RuntimeError("The collection is not open (a full sync may be running).")
        return self.col

    def _reviewer(self) -> Any:
        return None  # no Anki window here; the review is driven by the queue below

    def _notify(self, changes: Any) -> None:
        if self.dirty_since is None:
            self.dirty_since = time.time()

    # ---- syncing
    def _auth(self) -> Optional[Any]:
        a = self.settings.data.get("auth")
        return SyncAuth(hkey=a["hkey"], endpoint=a.get("endpoint") or None) if a else None

    def sync(self) -> str:
        """Normal sync; on a full-sync request only ever download. Returns a short status."""
        with self.lock:
            auth = self._auth()
            if not auth:
                return "not connected to AnkiWeb (open /ankiweb on this server once)"
            col = self._col()
            out = col.sync_collection(auth, sync_media=False)
            if out.new_endpoint:
                self.settings.data["auth"]["endpoint"] = out.new_endpoint
                self.settings.save()
                auth = self._auth()
            if out.required in (out.NO_CHANGES, out.NORMAL_SYNC):
                result = "synced"
            elif out.required == out.FULL_UPLOAD:
                # AnkiWeb is empty. Uploading could replace someone's real collection, so refuse.
                result = "AnkiWeb has no cards; nothing was uploaded"
            else:  # FULL_SYNC (conflict) or FULL_DOWNLOAD: take AnkiWeb's version
                col.close_for_full_sync()
                try:
                    col.full_upload_or_download(auth=auth, server_usn=None, upload=False)
                finally:
                    col.reopen(after_full_sync=True)
                result = "downloaded the collection from AnkiWeb (full sync)"
            self.dirty_since = None
            self.last_sync = time.time()
            self.last_sync_result = result
            log("sync: " + result)
            return result

    def sync_if_stale(self) -> None:
        if self._auth() and (self.dirty_since or time.time() - self.last_sync > STALE_AFTER):
            try:
                self.sync()
            except Exception as e:
                log("sync failed: %r" % (e,))

    def _sync_loop(self) -> None:
        while not self.stopping:
            time.sleep(2)
            if self.dirty_since and time.time() - self.dirty_since > SYNC_DELAY:
                try:
                    self.sync()
                except Exception as e:
                    log("background sync failed: %r" % (e,))
                    self.dirty_since = time.time()  # try again later

    def shutdown(self) -> None:
        self.stopping = True
        with self.lock:
            if self.dirty_since:
                try:
                    self.sync()
                except Exception as e:
                    log("final sync failed: %r" % (e,))
            if self.col:
                self.col.close()
                self.col = None

    # ---- review flow without a window: the current card is the head of the deck's queue
    def _deck(self) -> Optional[str]:
        return self.settings.data.get("deck")

    def _head(self) -> Optional[Tuple[Any, Any]]:
        col = self._col()
        name = self._deck()
        if not name:
            return None
        did = self._deck_id(name)
        if did is None:
            return None
        col.decks.select(did)
        q = col.sched.get_queued_cards(fetch_limit=1)
        if not q.cards:
            return None
        qc = q.cards[0]
        return Card(col, backend_card=qc.card), qc.states

    def _summary(self, card: Any, states: Any) -> Dict[str, Any]:
        col = self._col()
        labels = list(col.sched.describe_next_states(states))
        self.shown.setdefault(card.id, time.time())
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
            "buttons": {"%d %s" % (i + 1, EASE_NAMES[i + 1]): anki_bridge._ISOLATE.sub("", labels[i] or "")
                        for i in range(min(4, len(labels)))},
        }

    def _current(self) -> Optional[Dict[str, Any]]:
        head = self._head()
        return self._summary(*head) if head else None

    def _next_card(self, previous_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        return self.on_main(self._current)

    def _guarded_head(self, card_id: Optional[int]) -> Tuple[Optional[Tuple[Any, Any]], Optional[dict]]:
        head = self._head()
        if not head:
            return None, {"error": "No review is active (or nothing is due). Call start_review first."}
        if card_id is not None and head[0].id != int(card_id):
            return None, {"error": "The current card is not the one given.", "current_card": self._summary(*head)}
        return head, None

    # ---- tools
    def tool_list_decks(self, only_due: bool = True) -> Dict[str, Any]:
        self.sync_if_stale()
        return super().tool_list_decks(only_due)

    def tool_start_review(self, deck: str) -> Dict[str, Any]:
        self.sync_if_stale()

        def work() -> Dict[str, Any]:
            col = self._col()
            names = [d.name for d in col.decks.all_names_and_ids()]
            name = deck
            if name not in names:
                matches = [n for n in names if deck.lower() in n.lower()]
                if len(matches) != 1:
                    return {"error": "Deck not found", "candidates": matches[:15]}
                name = matches[0]
            self.settings.data["deck"] = name
            self.settings.save()
            card = self._current()
            if card is None:
                return {"deck": name, "done": True, "message": "Nothing else is due in this deck today."}
            return {"deck": name, "card": card}

        return self.on_main(work)

    def tool_rate_card(self, ease: int, card_id: Optional[int] = None) -> Dict[str, Any]:
        ease = int(ease)
        if ease not in EASE_NAMES:
            return {"error": "ease must be 1, 2, 3 or 4"}

        def work() -> Dict[str, Any]:
            head, err = self._guarded_head(card_id)
            if err:
                return err
            card, states = head
            col = self._col()
            # Answer time for Anki's statistics: since the card was first shown, at most a minute.
            card.timer_started = max(self.shown.pop(card.id, time.time()), time.time() - 60)
            # Anki's CardAnswer ratings are 0-based (AGAIN=0 … EASY=3); the buttons are 1-4.
            col.sched.answer_card(col.sched.build_answer(card=card, states=states, rating=ease - 1))
            self._notify(None)
            out: Dict[str, Any] = {"rated": {"card_id": card.id, "ease": ease, "label": EASE_NAMES[ease]}}
            nxt = self._current()
            if nxt is None:
                out.update(done=True, message="Done – nothing else is due in this deck today.")
            else:
                out["next_card"] = nxt
            return out

        return self.on_main(work)

    def _hide_current(self, kind: str, card_id: Optional[int], whole_note: bool) -> Dict[str, Any]:
        def work() -> Dict[str, Any]:
            head, err = self._guarded_head(card_id)
            if err:
                return err
            card = head[0]
            sched = self._col().sched
            if kind == "suspend":
                sched.suspend_notes([card.nid]) if whole_note else sched.suspend_cards([card.id])
            else:
                sched.bury_notes([card.nid]) if whole_note else sched.bury_cards([card.id], manual=True)
            self._notify(None)
            done = "suspended" if kind == "suspend" else "buried"
            out: Dict[str, Any] = {done: {"card_id": card.id, "front": html_to_text(card.question()),
                                          "scope": "whole note" if whole_note else "card"}}
            nxt = self._current()
            if nxt is None:
                out.update(done=True, message="Nothing else is due in this deck today.")
            else:
                out["next_card"] = nxt
            return out

        return self.on_main(work)

    def tool_undo_last_rating(self) -> Dict[str, Any]:
        def work() -> Dict[str, Any]:
            col = self._col()
            try:
                col.undo()
            except Exception as e:
                return {"error": "Nothing to undo (%s)" % e}
            self._notify(None)
            return {"undone": True, "card": self._current()}

        return self.on_main(work)

    def tool_end_review(self) -> Dict[str, str]:
        with self.lock:
            self.settings.data.pop("deck", None)
            self.settings.save()
        try:
            self.sync()
        except Exception as e:
            log("sync at end failed: %r" % (e,))
        return {"status": "ended"}

    def tool_sync(self) -> Dict[str, Any]:
        try:
            return {"status": self.sync()}
        except Exception as e:
            return {"error": "Sync failed: %s" % e}


# --------------------------------------------------------------------------- AnkiWeb setup page

PAGE = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Anki connector – AnkiWeb</title>
<style>body{font-family:-apple-system,system-ui,sans-serif;max-width:26rem;margin:3rem auto;padding:0 1rem}
input{width:100%%;padding:.6rem;margin:.3rem 0 1rem;font-size:1rem;box-sizing:border-box}
button{padding:.7rem 1.2rem;font-size:1rem}.msg{background:#f3f3f3;padding:.8rem;border-radius:6px}</style>
</head><body><h2>Connect to AnkiWeb</h2>%s
<p>Status: %s</p>
<form method="post" action="/ankiweb">
<label>Connector passphrase<input type="password" name="passphrase" autocomplete="off" required></label>
<label>AnkiWeb e-mail<input type="email" name="username" autocomplete="username" required></label>
<label>AnkiWeb password<input type="password" name="password" autocomplete="current-password" required></label>
<button type="submit">Connect and download my collection</button></form>
<p><small>The password is sent to AnkiWeb once and is not stored; this server keeps only AnkiWeb's
access key.</small></p></body></html>"""


def make_routes(bridge: CloudBridge, connector: server.ConnectorServer) -> dict:
    def status() -> str:
        a = bridge.settings.data.get("auth")
        if not a:
            return "not connected"
        return "connected as %s; last sync: %s" % (html.escape(a.get("user", "?")),
                                                    html.escape(bridge.last_sync_result))

    def page(h: Any, msg: str = "", code: int = 200) -> None:
        m = '<p class="msg">%s</p>' % html.escape(msg) if msg else ""
        h.send(code, PAGE % (m, status()), "text/html")

    def get(h: Any) -> None:
        page(h)

    def post(h: Any) -> None:
        form = {k: v[0] for k, v in parse_qs(h.body().decode()).items()}
        if connector.too_many_failures():
            return page(h, "Too many wrong attempts. Try again in 15 minutes.", 429)
        given = form.get("passphrase", "").strip().lower()
        if not server.hmac.compare_digest(given.encode(), connector.state.data["passphrase"].encode()):
            connector.failures.append(time.time())
            return page(h, "Wrong connector passphrase.", 401)
        try:
            with bridge.lock:
                auth = bridge._col().sync_login(form.get("username", ""), form.get("password", ""), None)
                bridge.settings.data["auth"] = {"hkey": auth.hkey, "endpoint": auth.endpoint or None,
                                                "user": form.get("username", "")}
                bridge.settings.save()
        except Exception as e:
            return page(h, "AnkiWeb login failed: %s" % e, 400)
        try:
            result = bridge.sync()
        except Exception as e:
            return page(h, "Logged in, but the first sync failed: %s" % e, 500)
        n = bridge.on_main(lambda: bridge._col().card_count())
        page(h, "Done: %s. %d cards on this server." % (result, n))

    return {("GET", "/ankiweb"): get, ("POST", "/ankiweb"): post}


# --------------------------------------------------------------------------- main


def main() -> None:
    port = int(os.environ.get("PORT", "8080"))
    host = (os.environ.get("PUBLIC_HOST") or "").strip().lower()
    bridge = CloudBridge(DATA_DIR)
    state_path = os.path.join(DATA_DIR, "state.json")
    connector = server.ConnectorServer(bridge, state_path, port, log=log, bind="0.0.0.0",
                                       allowed_hosts=(host,) if host else ())
    connector.extra_routes.update(make_routes(bridge, connector))
    wanted = (os.environ.get("CONNECTOR_PASSPHRASE") or "").strip().lower()
    st = connector.state
    if wanted and st.data.get("passphrase") != wanted:  # new passphrase: sign everyone out
        with st.lock:
            st.data.update(passphrase=wanted, clients={}, access={}, refresh={})
            st.save()
    connector.start()
    log("listening on :%d for %s (%d cards)" % (port, host or "localhost", bridge.col.card_count()))

    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    stop.wait()
    log("stopping")
    connector.stop()
    bridge.shutdown()
    log("stopped")


if __name__ == "__main__":
    main()
