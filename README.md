# Anki-MCP-Konnektor

Eigener Remote-MCP-Server, über den Claude (auch im Sprachchat auf dem Handy) Anki-Karten mit dir abfragt.
Er umhüllt [AnkiConnect](https://ankiweb.net/shared/info/2055492159) auf dem Laptop und ist über einen
Cloudflare-Tunnel unter `https://anki.noamschank.com/mcp` erreichbar.

```
Claude (Handy/Web) ──HTTPS──> Cloudflare (WAF) ──Tunnel──> cloudflared ──> anki-mcp :8790 ──> AnkiConnect :8765 ──> Anki
```

## Tools

| Tool | Zweck |
|---|---|
| `list_decks` | Stapel mit heute fälligen Karten (neu / Lernphase / Wiederholung) |
| `start_review(deck)` | Wiederholung starten, liefert erste Karte |
| `get_current_card` | Aktuelle Karte: `front`, `back` getrennt, Intervalle der vier Knöpfe |
| `rate_card(ease, card_id)` | 1 Nochmal, 2 Schwer, 3 Gut, 4 Einfach; liefert gleich die nächste Karte |
| `undo_last_rating` | Letzte Bewertung rückgängig |
| `end_review` | Zurück zur Stapelübersicht |

Beispiel im Sprachchat: „Lass uns Vocabulaire lernen.“ Claude liest die Vorderseite vor, wartet auf deine
Antwort, nennt die Rückseite und bewertet nach deiner Ansage („gut“, „nochmal“ …).

## Sicherheit

- **OAuth 2.1 mit Dynamic Client Registration und PKCE** (das, was claude.ai-Konnektoren für alle Pläne unterstützen).
  Registrieren dürfen sich nur Clients mit Claudes Callback `https://claude.ai/api/mcp/auth_callback`.
- Login-Seite `/login` mit einer zufälligen Passphrase (~129 Bit), nach 5 Fehlversuchen 15 Minuten Sperre.
- Access-Tokens 1 h, Refresh-Tokens 90 Tage und bei jeder Nutzung rotiert. Tokens nur als SHA-256 gespeichert.
- Cloudflare-WAF-Regel: `/mcp` nur aus Anthropics Netz (`160.79.104.0/21`, `2607:6bc0::/48`).
- Server lauscht nur auf `127.0.0.1`; AnkiConnect bleibt lokal.

## Installation (so ist es eingerichtet)

| Was | Wo |
|---|---|
| Code | `~/Library/Application Support/anki-mcp/app` (Klon dieses Repos) |
| Konfiguration (`config.json`) und OAuth-Zustand | `~/Library/Application Support/anki-mcp/` (nur für dich lesbar) |
| Passphrase | macOS-Schlüsselbund, Dienst `anki-mcp` |
| Tunnel-Token | `~/.cloudflared/anki-mcp.token` |
| Logs | `~/Library/Logs/anki-mcp/server.log`, `tunnel.log` |
| Autostart | `~/Library/LaunchAgents/com.noamschank.anki-mcp.plist`, `…anki-tunnel.plist`, `…anki-app.plist` |

Neu aufsetzen auf einem anderen Mac:

```bash
git clone https://github.com/noamschank/anki-mcp "$HOME/Library/Application Support/anki-mcp/app"
cd "$HOME/Library/Application Support/anki-mcp/app"
uv sync
uv run anki-mcp init --public-url https://anki.noamschank.com
```

Danach die drei LaunchAgents aus `deploy/` nach `~/Library/LaunchAgents/` kopieren (Pfade anpassen) und mit `launchctl bootstrap gui/$UID <datei>` laden und den Tunnel-Token aus dem Cloudflare-Dashboard
(Zero Trust → Networks → Tunnels → `anki-mcp`) in `~/.cloudflared/anki-mcp.token` speichern.

Cloudflare: Zone `noamschank.com` (Free). GitHub-Pages-Einträge stehen auf „DNS only“; Tunnel-Route
`anki.noamschank.com` → `http://127.0.0.1:8790`. DNS-Sicherung vor dem Umzug: `docs/dns-backup-2026-12-01.txt`.

## Konnektor in Claude eintragen

1. claude.ai → Einstellungen → Konnektoren → **Eigenen Konnektor hinzufügen**.
2. Name `Anki`, URL `https://anki.noamschank.com/mcp`, OAuth: automatisch registrieren.
3. Verbinden → Login-Seite → Passphrase einfügen:
   ```bash
   security find-generic-password -s anki-mcp -w | pbcopy
   ```
4. Der Konnektor steht dann auch in der Handy-App zur Verfügung.

## Passphrase wechseln

```bash
cd "$HOME/Library/Application Support/anki-mcp/app"
uv run anki-mcp init --public-url https://anki.noamschank.com
launchctl kickstart -k gui/$UID/com.noamschank.anki-mcp
```

Das meldet alle bestehenden Claude-Verbindungen ab; danach den Konnektor in Claude neu verbinden.

## Update

```bash
cd "$HOME/Library/Application Support/anki-mcp/app" && git pull && uv sync
launchctl kickstart -k gui/$UID/com.noamschank.anki-mcp
```

## Fehlersuche

- **Laptop muss wach sein und Anki offen.** Im Ruhezustand ist der Konnektor weg. Systemeinstellungen →
  Batterie → Optionen → „Automatischen Ruhezustand bei Netzbetrieb verhindern, wenn Display aus ist“.
- Status: `launchctl list | grep noamschank` (PID und Exit-Code 0 = läuft).
- Lokal: `curl localhost:8790/health` → `{"ok":true,"anki":true}`; `anki:false` heißt Anki/AnkiConnect läuft nicht.
- Öffentlich: `curl https://anki.noamschank.com/health`.
- Neu starten: `launchctl kickstart -k gui/$UID/com.noamschank.anki-mcp` bzw. `…anki-tunnel`.
- Logs: `tail -f ~/Library/Logs/anki-mcp/*.log`.
- „Gui review is not currently active“: In Anki ist gerade ein Dialog offen oder keine Wiederholung aktiv → `start_review` erneut.
- Vom Laptop aus liefert `POST /mcp` absichtlich 403 (WAF lässt nur Anthropic durch).
