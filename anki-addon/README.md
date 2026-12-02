# Claude Connector – Anki add-on

Study your Anki cards with Claude, including **voice chat in the Claude phone app**. Claude reads you
the front, you answer, it tells you the back and rates the card the way you say.

No Python, no command line, no domain. You need:

- **Anki** (desktop, version 23.10 or newer) on a **Mac** that stays awake while you study.
  Windows and Linux are not tested yet.
- **Tailscale** (free) to make the connector reachable for Claude
- A **Claude** plan that supports custom connectors

## Setup (about 5 minutes, once)

1. **Install the add-on.** Download `claude_connector.ankiaddon` from the
   [latest release](https://github.com/noamschank/anki-mcp/releases/latest), then in Anki:
   Tools → Add-ons → *Install from file…* → pick the file → restart Anki.
2. **Install Tailscale** from [tailscale.com/download](https://tailscale.com/download) and sign in
   (Google, Apple, Microsoft or GitHub account).
3. In Anki open **Tools → Claude Connector…**
   - Press **Turn on** under *Internet access*. The very first time, Tailscale opens a page asking you
     to allow Funnel; approve it and press **Turn on** again.
   - Copy the **URL** (it looks like `https://your-computer.tail1234.ts.net/mcp`).
4. In Claude (claude.ai in a browser): **Settings → Connectors → Add custom connector**.
   Name it `Anki`, paste the URL, leave the advanced settings empty, press **Add**, then **Connect**.
5. A login page opens. Back in Anki, press **Copy** next to the passphrase, paste it into the page and
   press **Allow Claude access**. Done – the connector now also works in the Claude phone app.

Try it: *"Let's study my Spanish deck."*

## Safety

- The connector runs inside Anki and listens only on your own computer. Tailscale Funnel gives it
  an HTTPS address so Claude's servers can reach it.
- Nobody can use it without the **passphrase**, which the add-on generates (125 bits, random) and
  shows only in Anki. After 5 wrong attempts the login is locked for 15 minutes.
- Only Claude can register as a client (its official callback address is enforced). Logins use
  OAuth 2.1 with PKCE; access tokens expire after 1 hour and refresh tokens rotate on every use.
  Tokens are stored only as hashes.
- **New…** next to the passphrase creates a new one and signs out every connected Claude account.
- **Turn off** under *Internet access* removes the public address immediately.
- Claude can only do what the ten tools allow: list decks, start/end a review, read the current card,
  rate, suspend or bury it, search cards, change the text of a card, undo the last action. It cannot
  delete cards or notes, and it only changes a card's text after you confirmed the new wording
  (fields with images or audio are left alone; undo restores the old text).

## Tools

| Tool | Purpose |
|---|---|
| `list_decks` | Decks with cards due today |
| `start_review(deck)` | Start a review; returns the first card |
| `get_current_card` | Front and back separately, plus the intervals of the four buttons |
| `rate_card(ease, card_id)` | 1 Again, 2 Hard, 3 Good, 4 Easy; returns the next card |
| `suspend_card(card_id, whole_note)` | Suspend the card (hidden until you unsuspend it in Anki's browser); returns the next card |
| `bury_card(card_id, whole_note)` | Bury the card until tomorrow; returns the next card |
| `search_cards(query, deck, limit)` | Search the whole collection (plain words or Anki search syntax); read-only |
| `edit_card(card_id, new_text, field)` | Change one field of a card, e.g. rename its front; asks you first |
| `undo_last_rating` | Undo the last rating, suspend, bury or edit |
| `end_review` | Back to the deck list |

## Troubleshooting

- **Claude says the connector is unreachable:** is the computer awake, Anki open, and Tailscale running?
  Check Tools → Claude Connector (press Refresh). To stop the computer from sleeping on a Mac:
  System Settings → Battery → Options → *Prevent automatic sleeping on power adapter when the display is off*.
- **"Port 8767 is busy":** change the port in Tools → Add-ons → Claude Connector → Config, restart Anki,
  then press Turn off / Turn on in the Claude Connector window.
- **Something went wrong and you want to see what happened:** the add-on keeps a request log
  (paths, status codes and tool names, no card content or tokens) in
  `addons21/claude_connector/user_files/connector.log` inside Anki's data folder.
- **A dialog is open in Anki:** close it; the connector drives Anki's normal review screen.

## Building from source

```bash
./anki-addon/build.sh   # creates anki-addon/dist/claude_connector.ankiaddon
```
