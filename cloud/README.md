# Claude Connector – cloud version (Fly.io)

The same connector as the [Anki add-on](../anki-addon/README.md), but running on a small server, so your
computer does not have to be on. The server keeps its own copy of your collection and syncs it with
**AnkiWeb**, like your phone does.

Cost: about $1–2 per month on [Fly.io](https://fly.io) (the server stops when idle and starts in a few
seconds when Claude calls it; 1 GB of storage is about $0.15). Fly.io needs a credit card.

## How it behaves

- It syncs with AnkiWeb when you start a review or list your decks, about 10 seconds after changes,
  when a review ends, and before the server stops.
- It **never uploads a whole collection** to AnkiWeb. If AnkiWeb asks for a full sync, the server
  downloads AnkiWeb's version (changes only on the server since the last sync are then lost).
- Pictures and audio are not copied to the server (Claude says "[image]" instead).
- Avoid studying on the server and in Anki on your computer at the same time; normal syncs merge,
  but the two copies only meet through AnkiWeb.

## Setup

You need: a Fly.io account with a card, an AnkiWeb account, and Claude with custom connectors.

```bash
curl -L https://fly.io/install.sh | sh          # installs flyctl to ~/.fly/bin
~/.fly/bin/flyctl auth login
git clone https://github.com/noamschank/anki-mcp && cd anki-mcp
APP=anki-mcp-$RANDOM
sed "s/CHANGE-ME/$APP/" cloud/fly.toml.example > fly.toml
sed -i.bak "s/^\[env\]/[env]\n  PUBLIC_HOST = \"$APP.fly.dev\"/" fly.toml && rm fly.toml.bak
~/.fly/bin/flyctl apps create $APP
~/.fly/bin/flyctl volumes create anki_data --app $APP --region fra --size 1 --yes
~/.fly/bin/flyctl secrets set --app $APP --stage CONNECTOR_PASSPHRASE="choose-a-long-random-passphrase"
~/.fly/bin/flyctl deploy --remote-only --ha=false
```

Then:

1. Sync Anki on your computer, so AnkiWeb is up to date.
2. Open `https://<APP>.fly.dev/ankiweb`, enter the connector passphrase and your AnkiWeb login. The
   server downloads your collection. Your AnkiWeb password is not stored, only AnkiWeb's access key.
3. In Claude: Settings → Connectors → Add custom connector, URL `https://<APP>.fly.dev/mcp`, then
   Connect and enter the connector passphrase.

Update later with `~/.fly/bin/flyctl deploy --remote-only` from the repository. Logs:
`~/.fly/bin/flyctl logs --app <APP>`.
