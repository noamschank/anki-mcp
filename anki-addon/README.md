# Claude Connector – Anki add-on

Study your Anki cards with Claude, including **voice chat in the Claude phone app**. Claude reads you
the front, you answer, it tells you the back and rates the card the way you say.

No Python, no command line, no domain. You need:

- **Anki** (desktop, version 23.10 or newer) on a computer that stays awake while you study.
  **Tested on Mac.** Windows and Linux are **experimental**: the add-on is built and automatically
  tested for them, but not yet tried on a real Windows or Linux computer. If you try it there,
  please [report how it went](https://github.com/noamschank/anki-mcp/issues).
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
     *Linux only:* if the window asks for a one-time permission, open a terminal, run the command it
     shows (`sudo tailscale set --operator=$USER`, asks for your computer password) and press
     **Turn on** again.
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
- Claude can only do what the 26 tools below allow. Read-only tools never change anything. Tools
  that change your collection are marked "WRITES" for Claude, and Claude is told to ask you before
  using them (except rating, burying and suspending during a review). **Deleting notes** is refused
  unless Claude passes an explicit confirmation, which it may only do after you said yes to deleting
  exactly those notes. Almost every change can be reverted right afterwards with "undo that"; changed deck options are
  reverted by setting the old values again (Claude gets them back after every change).
  Fields with images or audio are never overwritten by `edit_card`.

## Tools

| Tool | Writes? | Purpose |
|---|---|---|
| `list_decks` | – | Decks with cards due today |
| `start_review(deck)` | – | Open the review of a deck; returns the first card |
| `get_current_card` | – | Front and back separately, plus the intervals of the four buttons |
| `rate_card(ease, card_id)` | yes | 1 Again, 2 Hard, 3 Good, 4 Easy; returns the next card |
| `bury_card(card_id, whole_note)` | yes | Hide the card until tomorrow; returns the next card |
| `suspend_card(card_id, whole_note)` | yes | Suspend the card until it is unsuspended; returns the next card |
| `undo_last_rating` | yes | Undo the last change (rating, bury, suspend, edit, add, move, tags, delete) |
| `end_review` | – | Back to the deck list |
| `search_cards(query, deck, limit)` | – | Search the whole collection (plain words or Anki search syntax) |
| `get_note(note_id or card_id)` | – | All fields, tags, note type and cards of a note |
| `card_info(card_id)` | – | Due date, interval, ease, reviews, lapses of a card |
| `get_study_stats(deck, days, break_minutes)` | – | Reviews, cards, study time without breaks and ratings, in total, per deck and per day; for a single day also the study sessions. More than `break_minutes` (default 5) between two reviews count as a break |
| `get_note_types` | – | Note types and their field names |
| `add_note(deck, note_type, fields, tags)` | yes | Create a note; a duplicate is reported instead of added |
| `add_notes(notes, deck, note_type)` | yes | Create up to 100 notes; result per note (added / duplicate / error) |
| `edit_card(card_id, new_text, field)` | yes | Replace the text of one field, e.g. rename the front |
| `create_deck(name)` | yes | Create a deck or subdeck (`Parent::Child`) |
| `move_cards(card_ids, deck)` | yes | Move cards to another deck |
| `add_tags(note_ids, tags)` / `remove_tags(...)` | yes | Add or remove tags |
| `unsuspend_card(card_ids)` | yes | Unsuspend cards |
| `delete_notes(note_ids, confirm)` | yes | Delete notes and their cards; refused without `confirm: true` |
| `sync` | yes | Sync with AnkiWeb, like Anki's Sync button |
| `get_study_settings(deck)` | – | Global preferences and a deck's options (and which decks share its preset) |
| `set_preferences(settings)` | yes | Change global preferences: next day starts at, learn-ahead limit, timebox, FSRS, … |
| `set_deck_options(deck, settings, only_this_deck)` | yes | Change a deck's options: new cards/day, reviews/day, steps, intervals, retention, burying, leeches |

## Troubleshooting

- **Claude says the connector is unreachable:** is the computer awake, Anki open, and Tailscale running?
  Check Tools → Claude Connector (press Refresh). To keep the computer awake:
  - *Mac:* System Settings → Battery → Options → *Prevent automatic sleeping on power adapter when the
    display is off*.
  - *Windows:* Settings → System → Power & battery → Screen and sleep → *When plugged in, put my device
    to sleep after* → **Never**.
  - *Linux:* in your desktop's power settings, turn off automatic suspend.
- **Linux: "Tailscale is not installed" although it is:** your Anki is probably the Flatpak version,
  which cannot reach other programs. Install Anki from [apps.ankiweb.net](https://apps.ankiweb.net) instead.
- **"Port 8767 is busy":** change the port in Tools → Add-ons → Claude Connector → Config, restart Anki,
  then press Turn off / Turn on in the Claude Connector window.
- **Something went wrong and you want to see what happened:** the add-on keeps a request log
  (paths, status codes and tool names, no card content or tokens) in
  `addons21/claude_connector/user_files/connector.log` inside Anki's data folder.
- **A dialog is open in Anki:** close it; the connector drives Anki's normal review screen.

## Building from source

```bash
./anki-addon/build.sh                              # creates anki-addon/dist/claude_connector.ankiaddon
python -m unittest discover -s anki-addon/tests    # tests, no Anki needed
```

The tests run automatically on macOS, Windows and Linux (Python 3.9 and 3.13) for every change.
