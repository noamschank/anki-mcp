"""Thin async client for AnkiConnect plus helpers to turn card HTML into speakable text."""

from __future__ import annotations

import html
import re
from typing import Any

import httpx


class AnkiError(RuntimeError):
    pass


class AnkiConnect:
    def __init__(self, url: str = "http://127.0.0.1:8765", api_key: str | None = None):
        self.url = url
        self.api_key = api_key
        self._client = httpx.AsyncClient(timeout=15)

    async def call(self, action: str, **params: Any) -> Any:
        payload: dict[str, Any] = {"action": action, "version": 6, "params": params}
        if self.api_key:
            payload["key"] = self.api_key
        try:
            r = await self._client.post(self.url, json=payload)
        except httpx.HTTPError as e:
            raise AnkiError(
                "Anki ist nicht erreichbar. Läuft Anki mit AnkiConnect auf dem Laptop, und ist der Laptop wach?"
            ) from e
        data = r.json()
        if data.get("error"):
            raise AnkiError(str(data["error"]))
        return data.get("result")


# ---------------------------------------------------------------- HTML -> text

_BLOCK = re.compile(r"<\s*(br|/p|/div|/li|/h\d|/tr|hr)[^>]*>", re.I)
_LI = re.compile(r"<\s*li[^>]*>", re.I)
_DROP = re.compile(r"<\s*(style|script)[^>]*>.*?<\s*/\s*\1\s*>", re.I | re.S)
_IMG = re.compile(r"<\s*img[^>]*>", re.I)
_TAG = re.compile(r"<[^>]+>")
_SOUND = re.compile(r"\[sound:[^\]]*\]")
_ANSWER_SPLIT = re.compile(r"<hr[^>]*id\s*=\s*['\"]?answer['\"]?[^>]*>", re.I)


def html_to_text(s: str) -> str:
    s = _DROP.sub("", s or "")
    s = _SOUND.sub("", s)
    s = _IMG.sub(" [Bild] ", s)
    s = _LI.sub("\n• ", s)
    s = _BLOCK.sub("\n", s)
    s = _TAG.sub("", s)
    s = html.unescape(s).replace("\xa0", " ")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in s.splitlines()]
    out: list[str] = []
    for line in lines:
        if line or (out and out[-1]):
            out.append(line)
    return "\n".join(out).strip()


def split_back(answer_html: str) -> str:
    """Anki's answer HTML normally repeats the front, then <hr id=answer>, then the back."""
    parts = _ANSWER_SPLIT.split(answer_html or "", maxsplit=1)
    return parts[1] if len(parts) == 2 else (answer_html or "")


EASE_NAMES = {1: "Nochmal", 2: "Schwer", 3: "Gut", 4: "Einfach"}


def card_summary(card: dict[str, Any]) -> dict[str, Any]:
    buttons = card.get("buttons") or [1, 2, 3, 4]
    # Anki wraps numbers in Unicode isolation marks (U+2068/U+2069); strip them for speech.
    intervals = [re.sub("[\u2066-\u2069]", "", i) for i in (card.get("nextReviews") or [])]
    by_button = {
        f"{b} {EASE_NAMES.get(b, '?')}": (intervals[i] if i < len(intervals) else None)
        for i, b in enumerate(buttons)
    }
    return {
        "card_id": card.get("cardId"),
        "deck": card.get("deckName"),
        "note_type": card.get("modelName"),
        "front": html_to_text(card.get("question", "")),
        # For cloze cards there is no <hr id=answer>; the whole filled-in text is the back.
        "back": html_to_text(split_back(card.get("answer", ""))),
        "buttons": by_button,
    }
