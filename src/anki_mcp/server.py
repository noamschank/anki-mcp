"""Remote MCP server (Streamable HTTP) that lets Claude run Anki reviews through AnkiConnect."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import secrets
import string
import subprocess
import sys
from pathlib import Path
from typing import Annotated, Any

from pydantic import Field
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from .anki import EASE_NAMES, AnkiConnect, AnkiError, card_summary
from .auth import SCOPE, PassphraseOAuthProvider, hash_passphrase

DATA_DIR = Path(os.environ.get("ANKI_MCP_HOME", Path.home() / "Library/Application Support/anki-mcp"))
CONFIG = DATA_DIR / "config.json"
KEYCHAIN_SERVICE = "anki-mcp"

INSTRUCTIONS = """\
You help the user study Anki cards, often in voice chat. Speak the user's language. Flow:
1. list_decks shows the decks with cards due today. Ask which deck if it is unclear.
2. start_review starts the review and returns the first card.
3. Read ONLY the front and wait for the answer. Do not reveal the back beforehand.
4. Then read the back briefly or compare it with the answer, suggest a rating and mention the
   button intervals when useful. If the user names a rating themselves (Again/Hard/Good/Easy or 1-4,
   or the equivalent in their language), use it.
5. Call rate_card with the rating and the card_id; the result already contains the next card.
For voice: no formatting, read lists as flowing speech, keep it short.
"""


def load_config() -> dict[str, Any]:
    if not CONFIG.exists():
        sys.exit(f"No configuration at {CONFIG}. Run first: anki-mcp init --public-url https://...")
    return json.loads(CONFIG.read_text())


def build_server(cfg: dict[str, Any]) -> MCPServer:
    public_url = cfg["public_url"].rstrip("/")
    anki = AnkiConnect(cfg.get("ankiconnect_url", "http://127.0.0.1:8765"), cfg.get("ankiconnect_key"))
    provider = PassphraseOAuthProvider(public_url, cfg["passphrase_hash"], DATA_DIR / "oauth_state.json")

    mcp = MCPServer(
        name="Anki",
        instructions=INSTRUCTIONS,
        auth_server_provider=provider,
        auth=AuthSettings(
            issuer_url=public_url,
            resource_server_url=f"{public_url}/mcp",
            validate_token_resource=False,
            required_scopes=[SCOPE],
            client_registration_options=ClientRegistrationOptions(
                enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE]
            ),
            revocation_options=RevocationOptions(enabled=True),
        ),
    )

    async def current() -> dict[str, Any] | None:
        try:
            card = await anki.call("guiCurrentCard")
        except AnkiError as e:
            if "not currently active" in str(e):
                return None
            raise
        return card_summary(card) if card else None

    async def next_card(previous_id: int | None = None) -> dict[str, Any] | None:
        # Anki loads the next card asynchronously after answering; poll briefly.
        for _ in range(20):
            card = await current()
            if card is None or card["card_id"] != previous_id:
                return card
            await asyncio.sleep(0.1)
        return await current()

    @mcp.tool()
    async def list_decks(
        only_due: Annotated[bool, Field(description="Only show decks with cards due today")] = True,
    ) -> dict[str, Any]:
        """Lists the Anki decks (full path) with the cards due today: new, learning, review.
        A parent deck's counts include its subdecks."""
        ids = await anki.call("deckNamesAndIds")
        full_name = {v: k for k, v in ids.items()}
        stats = await anki.call("getDeckStats", decks=list(ids))
        decks = []
        for s in stats.values():
            d = {
                "deck": full_name.get(s["deck_id"], s["name"]),
                "new": s["new_count"],
                "learning": s["learn_count"],
                "review": s["review_count"],
            }
            if not only_due or d["new"] + d["learning"] + d["review"] > 0:
                decks.append(d)
        return {"decks": sorted(decks, key=lambda d: d["deck"])}

    @mcp.tool()
    async def start_review(
        deck: Annotated[str, Field(description="Exact deck name, e.g. 'OR::Haftpflichtrecht'")],
    ) -> dict[str, Any]:
        """Starts reviewing a deck in Anki and returns the first card."""
        names = await anki.call("deckNames")
        if deck not in names:
            matches = [n for n in names if deck.lower() in n.lower()]
            if len(matches) == 1:
                deck = matches[0]
            else:
                return {"error": "Deck not found", "candidates": matches[:15]}
        await anki.call("guiDeckReview", name=deck)
        card = await next_card()
        if card is None:
            return {"deck": deck, "done": True, "message": "Nothing else is due in this deck today."}
        return {"deck": deck, "card": card}

    @mcp.tool()
    async def get_current_card() -> dict[str, Any]:
        """Gets the current card: front and back separately, plus the intervals of the four buttons."""
        card = await current()
        if card is None:
            return {"active": False, "message": "No review is active. Call start_review first."}
        return {"active": True, "card": card}

    @mcp.tool()
    async def rate_card(
        ease: Annotated[int, Field(ge=1, le=4, description="1 Again, 2 Hard, 3 Good, 4 Easy")],
        card_id: Annotated[
            int | None, Field(description="card_id of the card to rate (guards against rating the wrong card)")
        ] = None,
    ) -> dict[str, Any]:
        """Rates the current card and returns the next card with its button intervals."""
        card = await current()
        if card is None:
            return {"error": "No review is active."}
        if card_id is not None and card["card_id"] != card_id:
            return {"error": "The current card is not the one given.", "current_card": card}
        if card["buttons"] and not any(k.startswith(f"{ease} ") for k in card["buttons"]):
            return {"error": f"Button {ease} is not available for this card.", "buttons": card["buttons"]}
        await anki.call("guiShowAnswer")
        ok = await anki.call("guiAnswerCard", ease=ease)
        if not ok:
            return {"error": "Anki rejected the rating."}
        nxt = await next_card(card["card_id"])
        result: dict[str, Any] = {"rated": {"card_id": card["card_id"], "ease": ease, "label": EASE_NAMES[ease]}}
        if nxt is None:
            result["done"] = True
            result["message"] = "Done – nothing else is due in this deck today."
        else:
            result["next_card"] = nxt
        return result

    @mcp.tool()
    async def undo_last_rating() -> dict[str, Any]:
        """Undoes the last rating and returns that card again."""
        ok = await anki.call("guiUndo")
        return {"undone": bool(ok), "card": await current()}

    @mcp.tool()
    async def end_review() -> dict[str, str]:
        """Ends the review and returns Anki to the deck list."""
        await anki.call("guiDeckBrowser")
        return {"status": "ended"}

    @mcp.custom_route("/login", methods=["GET", "POST"])
    async def login(request: Request) -> Response:
        return await provider.login_page(request)

    @mcp.custom_route("/health", methods=["GET"])
    async def health(request: Request) -> Response:
        try:
            await anki.call("version")
            return JSONResponse({"ok": True, "anki": True})
        except AnkiError:
            return JSONResponse({"ok": True, "anki": False}, status_code=503)

    return mcp


def serve() -> None:
    import uvicorn

    cfg = load_config()
    mcp = build_server(cfg)
    host = cfg.get("public_url").split("://", 1)[1].split("/")[0]
    app = mcp.streamable_http_app(
        stateless_http=True,
        json_response=True,
        host="127.0.0.1",
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=[host, "127.0.0.1:*", "localhost:*"],
            allowed_origins=[f"https://{host}", "https://claude.ai", "http://127.0.0.1:*", "http://localhost:*"],
        ),
    )
    uvicorn.run(app, host="127.0.0.1", port=int(cfg.get("port", 8790)), proxy_headers=True, forwarded_allow_ips="127.0.0.1")


def _new_passphrase() -> str:
    alphabet = string.ascii_lowercase + string.digits
    return "-".join("".join(secrets.choice(alphabet) for _ in range(5)) for _ in range(5))  # ~129 bits


def init(public_url: str, port: int) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(DATA_DIR, 0o700)
    passphrase = _new_passphrase()
    subprocess.run(
        ["security", "add-generic-password", "-U", "-a", os.environ.get("USER", "anki"), "-s", KEYCHAIN_SERVICE,
         "-l", "Anki MCP connector passphrase", "-w", passphrase],
        check=True,
    )
    cfg = json.loads(CONFIG.read_text()) if CONFIG.exists() else {}
    cfg.update(public_url=public_url.rstrip("/"), port=port, passphrase_hash=hash_passphrase(passphrase))
    CONFIG.write_text(json.dumps(cfg, indent=2))
    os.chmod(CONFIG, 0o600)
    # Changing the passphrase also logs out every existing Claude connection.
    (DATA_DIR / "oauth_state.json").unlink(missing_ok=True)
    print(f"Configuration written: {CONFIG}")
    print(f"Passphrase stored in the Keychain (service '{KEYCHAIN_SERVICE}'). Copy it to the clipboard with:")
    print(f"  security find-generic-password -s {KEYCHAIN_SERVICE} -w | pbcopy")


def main() -> None:
    p = argparse.ArgumentParser(prog="anki-mcp")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve", help="Start the server")
    i = sub.add_parser("init", help="Create the configuration and a new passphrase")
    i.add_argument("--public-url", required=True)
    i.add_argument("--port", type=int, default=8790)
    args = p.parse_args()
    if args.cmd == "serve":
        serve()
    else:
        init(args.public_url, args.port)


if __name__ == "__main__":
    main()
