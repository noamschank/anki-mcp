# Anki MCP connector

A self-hosted remote MCP server that lets Claude quiz you on your Anki cards, including in voice chat
on your phone. It wraps [AnkiConnect](https://ankiweb.net/shared/info/2055492159) on the laptop and is
reachable through a Cloudflare Tunnel at `https://anki.noamschank.com/mcp`.

> **Want to use this yourself?** Use the **Anki add-on** in [`anki-addon/`](anki-addon/README.md):
> no Python, no domain, no Cloudflare – just the add-on plus the free Tailscale app.
> The rest of this README describes the original self-hosted setup.

```
Claude (phone/web) ──HTTPS──> Cloudflare (WAF) ──tunnel──> cloudflared ──> anki-mcp :8790 ──> AnkiConnect :8765 ──> Anki
```

## Tools

| Tool | Purpose |
|---|---|
| `list_decks` | Decks with cards due today (new / learning / review) |
| `start_review(deck)` | Start a review; returns the first card |
| `get_current_card` | Current card: `front` and `back` separately, plus the intervals of the four buttons |
| `rate_card(ease, card_id)` | 1 Again, 2 Hard, 3 Good, 4 Easy; returns the next card right away |
| `undo_last_rating` | Undo the last rating |
| `end_review` | Back to the deck list |

Example in voice chat: "Let's study Vocabulaire." Claude reads the front, waits for your answer, tells
you the back and rates the card the way you say ("good", "again", …).

## Security

- **OAuth 2.1 with Dynamic Client Registration and PKCE**, which claude.ai custom connectors support on every plan.
  Only clients with Claude's callback `https://claude.ai/api/mcp/auth_callback` may register.
- A `/login` page protected by a random passphrase (~129 bits); 5 failed attempts lock it for 15 minutes.
- Access tokens last 1 h; refresh tokens last 90 days and rotate on every use. Tokens are stored only as SHA-256 hashes.
- A Cloudflare WAF rule allows `/mcp` only from Anthropic's network (`160.79.104.0/21`, `2607:6bc0::/48`).
- The server listens on `127.0.0.1` only; AnkiConnect stays local.

## Installation (current setup)

| What | Where |
|---|---|
| Code | `~/Library/Application Support/anki-mcp/app` (a clone of this repo) |
| Configuration (`config.json`) and OAuth state | `~/Library/Application Support/anki-mcp/` (readable only by you) |
| Passphrase | macOS Keychain, service `anki-mcp` |
| Tunnel token | `~/.cloudflared/anki-mcp.token` |
| Logs | `~/Library/Logs/anki-mcp/server.log`, `tunnel.log` |
| Autostart | `~/Library/LaunchAgents/com.noamschank.anki-mcp.plist`, `…anki-tunnel.plist`, `…anki-app.plist` |

Setting it up again on another Mac:

```bash
git clone https://github.com/noamschank/anki-mcp "$HOME/Library/Application Support/anki-mcp/app"
cd "$HOME/Library/Application Support/anki-mcp/app"
uv sync
uv run anki-mcp init --public-url https://anki.noamschank.com
```

Then copy the three LaunchAgents from `deploy/` to `~/Library/LaunchAgents/` (adjust the paths), load each
with `launchctl bootstrap gui/$UID <file>`, and save the tunnel token from the Cloudflare dashboard
(Zero Trust → Networks → Tunnels → `anki-mcp`) to `~/.cloudflared/anki-mcp.token`.

Cloudflare: zone `noamschank.com` (Free plan). The GitHub Pages records are set to "DNS only"; the tunnel
route is `anki.noamschank.com` → `http://127.0.0.1:8790`. DNS backup from before the move:
`docs/dns-backup-2026-12-01.txt`.

## Adding the connector in Claude

1. claude.ai → Settings → Connectors → **Add custom connector**.
2. Name `Anki`, URL `https://anki.noamschank.com/mcp`, OAuth: register automatically.
3. Connect → login page → paste the passphrase:
   ```bash
   security find-generic-password -s anki-mcp -w | pbcopy
   ```
4. The connector is then also available in the phone app.

## Changing the passphrase

```bash
cd "$HOME/Library/Application Support/anki-mcp/app"
uv run anki-mcp init --public-url https://anki.noamschank.com
launchctl kickstart -k gui/$UID/com.noamschank.anki-mcp
```

This signs out every existing Claude connection; reconnect the connector in Claude afterwards.

## Updating

```bash
cd "$HOME/Library/Application Support/anki-mcp/app" && git pull && uv sync
launchctl kickstart -k gui/$UID/com.noamschank.anki-mcp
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

## Troubleshooting

- **The laptop must be awake and Anki open.** While the laptop sleeps, the connector is gone. System Settings →
  Battery → Options → "Prevent automatic sleeping on power adapter when the display is off".
- Status: `launchctl list | grep noamschank` (a PID and exit code 0 mean it is running).
- Locally: `curl localhost:8790/health` → `{"ok":true,"anki":true}`; `anki:false` means Anki/AnkiConnect is not running.
- Publicly: `curl https://anki.noamschank.com/health`.
- Restart: `launchctl kickstart -k gui/$UID/com.noamschank.anki-mcp` or `…anki-tunnel`.
- Logs: `tail -f ~/Library/Logs/anki-mcp/*.log`.
- "Gui review is not currently active": a dialog is open in Anki or no review is running → call `start_review` again.
- From the laptop, `POST /mcp` returns 403 on purpose (the WAF only lets Anthropic through).
- A network whose DNS still has the old nameservers cached (e.g. the university Wi-Fi right after the move)
  may not find `anki.noamschank.com` for a while. Claude is unaffected; for the one-time login, use another network.
