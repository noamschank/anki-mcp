# AnkiWeb add-on listing

Text for the add-on page on ankiweb.net/shared/addons. Upload `anki-addon/dist/claude_connector.ankiaddon`
(built with `anki-addon/build.sh`) and paste the fields below.

**Title:** Claude Connector – study your cards with Claude (voice chat)

**Tags:** claude ai voice review mcp

**Support page:** https://github.com/noamschank/anki-mcp/issues

**Description:**

Study your Anki cards with Claude, including voice chat in the Claude phone app. Claude reads you the
front, waits for your answer, tells you the back and rates the card the way you say. You can review
while walking, cooking or commuting, hands-free.

Claude can also search your cards, add and edit notes, manage tags and decks, change study settings and
sync with AnkiWeb (25 tools in all). Tools that change your collection are marked for Claude, which is
told to ask you first; deleting notes needs your explicit yes, and almost every change can be undone.

What you need:
- Anki 23.10 or newer, on a computer that stays awake while you study (tested on Mac; Windows and Linux experimental)
- Tailscale (free), which gives the add-on an HTTPS address Claude can reach
- A Claude plan with custom connectors (every plan, including Free with one custom connector)

Setup takes about five minutes: install the add-on and Tailscale, press "Turn on" under
Tools → Claude Connector, paste the URL into Claude under Settings → Connectors → Add custom connector,
and log in with the passphrase the add-on shows you.

Safety: the add-on listens only on your computer; Tailscale Funnel exposes it over HTTPS. Nobody can use
it without the random passphrase (125 bits, locked after 5 wrong attempts). Logins use OAuth 2.1 with
PKCE, only Claude can register, tokens expire after an hour and are stored as hashes. "Turn off" removes
the public address at once.

Full instructions, the tool list and the source code: https://github.com/noamschank/anki-mcp

License: AGPL-3.0-or-later. Not affiliated with Ankitects or Anthropic.
