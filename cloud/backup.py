"""Back up the collection on the sync server to the releases of a private GitHub repository.

Works like one more device that only ever downloads: it logs in to the sync server, fetches the whole
collection with its media into an empty folder, and packs it into a .colpkg file that Anki can import
(File > Import). The file is restored once as a check before it is uploaded. Old backups are thinned
out: the newest 7 days, the newest of each of the last 4 weeks and of the last 12 months are kept.

Run by the workflow in cloud/backup-workflow.yml.example, inside the private repository's checkout.
Never point GH_REPO at a public repository: its releases can be downloaded by anyone (refused below).

Environment:
  SYNC_URL   address of the sync server, e.g. https://my-anki.fly.dev/
  SYNC_USER  "username:password", as entered in Anki
  GH_REPO    owner/name of the private repository; GH_TOKEN: a token that may write its releases
"""

from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
import time
from typing import Any, Iterable, List, Set, Tuple

from anki.collection import Collection
from anki._backend import RustBackend
from anki.errors import NetworkError, SyncError

PREFIX = "anki-"
DAYS, WEEKS, MONTHS = 7, 4, 12


def download_media(col: Collection, auth: Any, timeout: float) -> None:
    """A media sync can break off, e.g. when an answer arrives cut short. Files that arrived are kept,
    so start again as long as each attempt gets further. Anki compares the totals at the end."""
    end, have, stuck = time.time() + timeout, 0, 0
    while True:
        try:
            col.sync_media(auth)
            while col.media_sync_status().active:  # raises if the media sync failed
                if time.time() > end:
                    raise RuntimeError("Downloading the media took too long.")
                time.sleep(0.5)
            return
        except (SyncError, NetworkError) as e:
            now = len(os.listdir(col.media.dir()))
            stuck = 0 if now > have else stuck + 1
            print("media download interrupted after %d files (%s)" % (now, e))
            if stuck >= 25:
                raise
            have = now
            time.sleep(2)


def download(url: str, user: str, folder: str, media_timeout: float = 1200) -> str:
    """Download collection and media into the empty folder; returns the path of the .colpkg."""
    name, password = user.split(":", 1)
    col = Collection(os.path.join(folder, "collection.anki2"))
    try:
        auth = col.sync_login(name, password, url.rstrip("/") + "/")
        out = col.sync_collection(auth, sync_media=False)
        # The local collection is empty and disposable: always take the server's version.
        if out.new_endpoint:
            auth.endpoint = out.new_endpoint
        col.close_for_full_sync()
        col.full_upload_or_download(auth=auth, server_usn=None, upload=False)
        col.reopen(after_full_sync=True)
        download_media(col, auth, media_timeout)
        path = os.path.join(folder, "backup.colpkg")
        col.export_collection_package(path, include_media=True, legacy=False)
        return path
    finally:
        col.close()


def check(path: str) -> Tuple[int, int]:
    """Restore the backup into a scratch folder; returns its number of cards and media files."""
    with tempfile.TemporaryDirectory() as tmp:
        target, media = os.path.join(tmp, "collection.anki2"), os.path.join(tmp, "collection.media")
        os.mkdir(media)
        RustBackend().import_collection_package(col_path=target, backup_path=path, media_folder=media,
                                                media_db=os.path.join(tmp, "collection.media.db2"))
        col = Collection(target)
        try:
            if col.db.scalar("pragma integrity_check") != "ok":
                raise RuntimeError("The downloaded collection is damaged.")
            return col.card_count(), len(os.listdir(media))
        finally:
            col.close()


def to_keep(dates: Iterable[dt.date]) -> Set[dt.date]:
    newest_first = sorted(set(dates), reverse=True)
    keep = set(newest_first[:DAYS])
    for count, period in ((WEEKS, lambda d: tuple(d.isocalendar())[:2]), (MONTHS, lambda d: (d.year, d.month))):
        seen: List[tuple] = []
        for d in newest_first:
            if period(d) not in seen:
                seen.append(period(d))
                if len(seen) <= count:
                    keep.add(d)
    return keep


def gh(*args: str) -> str:
    return subprocess.run(["gh", *args], check=True, stdout=subprocess.PIPE, text=True).stdout


def backups() -> List[Tuple[dt.date, int]]:
    """Existing backups as (date, number of cards), newest first. Other releases are left alone."""
    out = []
    for r in json.loads(gh("release", "list", "--limit", "200", "--json", "tagName,name")):
        try:
            date = dt.date.fromisoformat(r["tagName"][len(PREFIX):])
            cards = int(r["name"].split("(")[1].split()[0])
        except (ValueError, IndexError):
            continue
        if r["tagName"].startswith(PREFIX):
            out.append((date, cards))
    return sorted(out, reverse=True)


def main() -> None:
    if json.loads(gh("repo", "view", os.environ["GH_REPO"], "--json", "isPrivate"))["isPrivate"] is not True:
        sys.exit("Refused: the backup repository is not private.")
    today = dt.datetime.now(dt.timezone.utc).date()
    with tempfile.TemporaryDirectory() as tmp:
        path = download(os.environ["SYNC_URL"], os.environ["SYNC_USER"], tmp)
        cards, media = check(path)
        if not cards:
            raise RuntimeError("The sync server has no cards; nothing was backed up.")
        old = backups()
        tag = PREFIX + today.isoformat()
        final = os.path.join(tmp, tag + ".colpkg")
        os.rename(path, final)
        shrunk = bool(old) and cards < old[0][1] / 2
        if today in [d for d, _ in old]:
            if shrunk:
                sys.exit("Today's backup has %d cards, now there are only %d: kept the earlier one." % (old[0][1], cards))
            gh("release", "delete", tag, "--yes", "--cleanup-tag")
        gh("release", "create", tag, final, "--title", "%s (%d cards)" % (today, cards),
           "--notes", "%d cards, %d media files. Restore: File > Import in Anki." % (cards, media))
        print("saved %s: %d cards, %d media files, %.1f MB" % (tag, cards, media, os.path.getsize(final) / 1e6))
    if shrunk:
        # Probably an accident on the server. Keep every old backup and make the run fail, so GitHub sends a mail.
        sys.exit("Warning: only %d cards, the previous backup had %d. No old backups were deleted." % (cards, old[0][1]))
    dates = [d for d, _ in old] + [today]
    for d in sorted(set(dates) - to_keep(dates)):
        gh("release", "delete", PREFIX + d.isoformat(), "--yes", "--cleanup-tag")
        print("deleted", d)


if __name__ == "__main__":
    main()
