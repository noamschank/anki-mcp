# Claude Connector – cloud version (Fly.io)

The same connector as the [Anki add-on](../anki-addon/README.md), but running on a small server, so your
computer does not have to be on. The server keeps its own copy of your collection and runs **Anki's own
sync server** next to the connector. You point Anki on your computer and phone at that sync server instead
of AnkiWeb, so all your devices and Claude see the same cards.

> **Earlier versions synced with AnkiWeb. That is not allowed:** AnkiWeb's terms permit only the official
> Anki apps to sync with it, and Anki support confirmed that this connector counts as a third-party client.
> If you set up the cloud version before December 2026, follow [Moving from AnkiWeb](#moving-from-ankiweb).

Cost: about $1–2 per month on [Fly.io](https://fly.io) (the server stops when idle and starts in a few
seconds when Claude or one of your devices calls it; 1 GB of storage is about $0.15). Fly.io needs a credit card.

## How it behaves

- Your devices sync with `https://<APP>.fly.dev/` (same address as the connector; Fly.io provides HTTPS).
- The connector's copy syncs with the sync server when you start a review or list your decks, about
  10 seconds after changes, when a review ends, and before the server stops.
- The connector **never uploads a whole collection**. If the sync server asks for a full sync, the
  connector downloads; if the sync server is still empty, it does nothing and tells you to upload from
  your computer first.
- AnkiWeb is not used at all: no reviewing on ankiweb.net and no AnkiWeb copy. Anki's automatic backups
  on your computer still run. Shared decks from ankiweb.net download as before.
- Anki's messages still say "AnkiWeb" when it syncs with your server; that is normal.
- Pictures and audio: your devices sync them to the server (they take space on the Fly.io volume; enlarge
  it with `flyctl volumes extend` if needed). Claude does not read them out (it says "[image]").
- Five wrong connector passphrases or sync passwords within 15 minutes lock both for 15 minutes.

## Setup

You need: a Fly.io account with a card, Claude with custom connectors, and Anki 2.1.66 or newer on your
devices (AnkiMobile and AnkiDroid: a current version).

```bash
curl -L https://fly.io/install.sh | sh          # installs flyctl to ~/.fly/bin
~/.fly/bin/flyctl auth login
git clone https://github.com/noamschank/anki-mcp && cd anki-mcp
APP=anki-mcp-$RANDOM
sed "s/CHANGE-ME/$APP/" cloud/fly.toml.example > fly.toml
sed -i.bak "s/^\[env\]/[env]\n  PUBLIC_HOST = \"$APP.fly.dev\"/" fly.toml && rm fly.toml.bak
~/.fly/bin/flyctl apps create $APP
~/.fly/bin/flyctl volumes create anki_data --app $APP --region fra --size 1 --yes
SYNC_PASSWORD=$(openssl rand -base64 18 | tr -d '/+=')
echo "Sync server: https://$APP.fly.dev/   user: anki   password: $SYNC_PASSWORD"   # write this down
~/.fly/bin/flyctl secrets set --app $APP --stage CONNECTOR_PASSPHRASE="choose-a-long-random-passphrase" \
  SYNC_USER="anki:$SYNC_PASSWORD"
~/.fly/bin/flyctl deploy --remote-only --ha=false
```

Then connect your devices, **computer first**:

1. **Anki on your computer:** Preferences → Syncing → *Self-hosted sync server*: enter
   `https://<APP>.fly.dev/`. If you are logged in to AnkiWeb, log out there. Press Sync, log in with
   user `anki` and your sync password, and choose **Upload** when Anki asks. Your collection is now on
   your server.
2. **Phone or tablet** (AnkiMobile: Settings → Syncing; AnkiDroid: Settings → Sync → Custom sync
   server): enter the same address, log out of AnkiWeb, sync, log in with the same user and password, and
   choose **Download**.
3. **Claude:** Settings → Connectors → Add custom connector, URL `https://<APP>.fly.dev/mcp`, then
   Connect and enter the connector passphrase.

Update later with `~/.fly/bin/flyctl deploy --remote-only` from the repository. Logs:
`~/.fly/bin/flyctl logs --app <APP>`.

### Automatic updates with GitHub Actions

`.github/workflows/deploy-cloud.yml` deploys whenever the server's code changes on `main`, after the
tests pass. It keeps the app's current Fly configuration. To turn it on (once, after the first deploy):

1. Create a token that can only manage this app, valid for one year:
   `~/.fly/bin/flyctl tokens create deploy --app <APP> --name github-actions --expiry 8760h`
2. In the GitHub repository, Settings → Secrets and variables → Actions → New repository secret:
   `FLY_API_TOKEN` (the whole output, including `FlyV1`) and `FLY_APP` (the app's name).
3. Actions → *Deploy cloud version* → Run workflow.

Without these secrets the workflow only runs the tests.

## Nightly backup

`cloud/backup.py` keeps copies of the collection, media included, outside Fly.io: in the releases of a
**private** GitHub repository. It signs in to the sync server like one more device and only downloads.
Each backup is restored once as a check. It keeps the newest 7 days, 4 weeks and 12 months, so there are
never more than 23 files. If the collection suddenly has less than half its cards, it deletes nothing
and the run fails, so GitHub sends you a mail.

1. Create a private GitHub repository, e.g. `anki-backup`, and copy
   [`backup-workflow.yml.example`](backup-workflow.yml.example) to `.github/workflows/backup.yml` in it.
2. In that repository, Settings → Secrets and variables → Actions, add `SYNC_URL`
   (`https://<APP>.fly.dev/`) and `SYNC_USER` (`anki:<sync password>`, as set up above).
3. Actions → *Anki backup* → Run workflow, to try it.

**Restore:** download the newest `.colpkg` from the repository's releases and open it in Anki on your
computer (File → Import). It replaces the collection there. At the next sync, choose **Upload**.

## Moving from AnkiWeb

If your server was set up with the old `/ankiweb` page, it still syncs with AnkiWeb until you update it.

1. **Stop it syncing with AnkiWeb now**, before anything else: `~/.fly/bin/flyctl scale count 0 --app <APP>`.
2. **Sync Anki on your computer** with AnkiWeb one last time (the official app may do that), so it has
   everything, including reviews you did with Claude.
3. **Update** from the repository: `git pull`, then set the sync password and deploy:
   ```bash
   SYNC_PASSWORD=$(openssl rand -base64 18 | tr -d '/+=')
   echo "user: anki   password: $SYNC_PASSWORD"   # write this down
   ~/.fly/bin/flyctl secrets set --app <APP> --stage SYNC_USER="anki:$SYNC_PASSWORD"
   ~/.fly/bin/flyctl deploy --remote-only --ha=false
   ```
   On start, the new version deletes the AnkiWeb access key the old one stored. Your connector login in
   Claude keeps working.
4. **Connect your devices** as in steps 1–2 of the setup above (computer: Upload; phone: Download). The
   connector then downloads from your server on its next sync.
5. Optionally change your AnkiWeb password, so no old access key works anymore.
