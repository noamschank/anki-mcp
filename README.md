# Claude Connector for Anki

Study your Anki cards with Claude, including **voice chat in the Claude phone app**: Claude reads you
the front, waits for your answer, tells you the back and rates the card the way you say. It can also
search your cards, create and edit notes, manage tags and decks, change your study settings and sync
– 26 tools in all.

> **Cloud version users:** earlier versions synced with AnkiWeb, which AnkiWeb's terms do not allow for
> third-party clients. Please update: see [Moving from AnkiWeb](cloud/README.md#moving-from-ankiweb).
> The Anki add-on is not affected.

## Two ways to run it

| | [Cloud version](cloud/README.md) | [Anki add-on](anki-addon/README.md) |
|---|---|---|
| Your computer | can be **off** | must be on, with Anki open |
| Runs on | a small server at Fly.io | your computer, inside Anki |
| Your cards | a copy on the server, synced through **your own Anki sync server** (same server) | your Anki directly |
| Cost | about $1–2 a month (Fly.io, credit card) | free |
| Also needs | your devices switched from AnkiWeb to your sync server | the free Tailscale app |
| Setup | a few terminal commands, once | install the add-on, press two buttons |
| Pictures/audio | not copied (Claude says "[image]") | – (voice chat cannot show them either way) |

Both use the same connector code and tools; you add either one in Claude under Settings → Connectors →
*Add custom connector*, and log in with a passphrase.

```
Cloud:   Claude ──HTTPS──> Fly.io server (connector + own collection + Anki sync server) <──sync── your devices
Add-on:  Claude ──HTTPS──> Tailscale Funnel ──> your computer: Anki + add-on
```

## Tools

| Group | Tools |
|---|---|
| Reviewing | `list_decks`, `start_review`, `get_current_card`, `rate_card`, `bury_card`, `suspend_card`, `undo_last_rating`, `end_review` |
| Finding | `search_cards`, `get_note`, `card_info`, `get_study_stats`, `get_note_types` |
| Changing | `add_note`, `add_notes`, `edit_card`, `create_deck`, `move_cards`, `add_tags`, `remove_tags`, `unsuspend_card`, `delete_notes`, `sync` |
| Settings | `get_study_settings`, `set_preferences`, `set_deck_options` |

Tools that change the collection are marked as writing for Claude, which is told to ask before using them
(except rating, burying and suspending during a review). `delete_notes` is refused unless Claude passes an
explicit confirmation after you agreed; so are settings that affect existing cards (switching FSRS, FSRS
parameters, reordering new cards, rescheduling). Details: [tool table](anki-addon/README.md#tools).

## Security

- Login with **OAuth 2.1** (dynamic client registration, PKCE), which Claude's custom connectors support
  on every plan. Only Claude's own callback address can register.
- The login page asks for a random **passphrase** (125 bits); 5 wrong attempts lock it for 15 minutes.
- Access tokens last 1 hour; refresh tokens rotate on every use; tokens are stored only as hashes.
- Cloud version: never talks to AnkiWeb. Its sync server is only reachable through the connector's HTTPS
  address; wrong sync passwords count towards the same lockout. The connector never uploads a whole
  collection to the sync server.

## Repository

| Folder | What |
|---|---|
| `anki-addon/` | the add-on (`claude_connector/`), its tests and `build.sh` |
| `cloud/` | the cloud version: `cloud_app.py`, `Dockerfile`, `fly.toml.example` |
| `docs/` | the [original self-hosted setup](docs/legacy-self-hosted.md) (retired; code in `src/`, `deploy/`) |

The cloud version reuses the add-on's `server.py` (MCP + OAuth), `anki_bridge.py` (tools) and `study_settings.py` (settings table); only the
review flow without an Anki window, the sync server and its proxy live in `cloud/cloud_app.py`.
Tests run on macOS, Windows and Linux for every change:

```bash
python -m unittest discover -s anki-addon/tests                                   # no Anki needed
uv run --python 3.13 --with anki==26.9.5 python -m unittest discover -s cloud     # cloud version
```

## Development: never open the live collection directly

While Anki is running, **never open `Anki2/<profile>/collection.anki2` with anything but Anki itself**:
not with the `sqlite3` CLI (not even `.backup`, `PRAGMA quick_check` or `-readonly`), not with a
second `anki.collection.Collection`, not with any other SQLite tool. Go through AnkiConnect or the
add-on's `AnkiBridge` only.

Why: Anki opens the collection with `locking_mode=exclusive` and a WAL journal. It keeps the WAL
index in its own memory instead of the shared `-shm` file, so another process that opens the file
cannot see Anki's state, and the two corrupt each other. On 2 Dec 2026 a single
`sqlite3 collection.anki2 ".backup …"` run while Anki was open (to get test data for the cloud
version) left the collection with zeroed pages and "database disk image is malformed". Anki kept
working from memory for hours and only failed when the profile was reopened; the backups it made
in the meantime were broken too.

To get a copy of the collection for testing:

- take the newest backup from `Anki2/<profile>/backups/*.colpkg` and restore it into a scratch
  folder with `anki._backend.RustBackend().import_collection_package(...)`, or
- quit Anki completely first, then copy `collection.anki2` together with its `-wal` file.

The cloud version is not affected: it has its own collection on the server volume (`DATA_DIR`).

## License

Copyright (C) 2026 Noam Schank. This program is free software: you can redistribute it and/or
modify it under the terms of the [GNU Affero General Public License](LICENSE) as published by the
Free Software Foundation, either version 3 of the License, or (at your option) any later version.
It builds on [Anki](https://github.com/ankitects/anki), which is licensed under the AGPL-3.0 or later.
This project is not affiliated with or endorsed by Ankitects or Anthropic.
