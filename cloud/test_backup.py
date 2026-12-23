"""Backup from a real local sync server, with a stand-in for the gh command.
Run: uv run --python 3.13 --with anki==26.9.5 python -m unittest discover -s cloud -p test_backup.py"""

import datetime as dt
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "anki-addon", "claude_connector"))
sys.path.insert(0, HERE)
import backup  # noqa: E402
import cloud_app  # noqa: E402
from anki.collection import Collection  # noqa: E402
from test_cloud import free_port  # noqa: E402


class RotationTest(unittest.TestCase):
    def test_two_years_of_daily_backups_stay_few(self):
        dates, start = [], dt.date(2026, 1, 1)
        for i in range(730):
            dates.append(start + dt.timedelta(days=i))
            dates = sorted(backup.to_keep(dates))
            self.assertLessEqual(len(dates), 7 + 4 + 12)
        self.assertEqual(dates[-7:], [start + dt.timedelta(days=i) for i in range(723, 730)])
        self.assertEqual(len({(d.year, d.month) for d in dates}), 12)


class FakeGitHub:
    def __init__(self):
        self.releases, self.files, self.private = {}, {}, True

    def __call__(self, *args):
        if args[:2] == ("repo", "view"):
            return json.dumps({"isPrivate": self.private})
        if args[:2] == ("release", "list"):
            return json.dumps([{"tagName": t, "name": n} for t, n in self.releases.items()])
        if args[:2] == ("release", "create"):
            self.releases[args[2]] = args[args.index("--title") + 1]
            with open(args[3], "rb") as f:
                self.files[args[2]] = f.read()
        if args[:2] == ("release", "delete"):
            del self.releases[args[2]]
        return ""


class BackupTest(unittest.TestCase):
    USER = "me:correct-horse"

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.sync = cloud_app.SyncServer(self.dir, self.USER, free_port())
        self.sync.wait_ready()
        self.device = Collection(os.path.join(self.dir, "device.anki2"))
        self.github = FakeGitHub()
        env = {"SYNC_URL": self.sync.endpoint, "SYNC_USER": self.USER, "GH_REPO": "me/private"}
        for p in (mock.patch.object(backup, "gh", self.github), mock.patch.dict(os.environ, env)):
            p.start()
            self.addCleanup(p.stop)
        self.today = backup.PREFIX + dt.datetime.now(dt.timezone.utc).date().isoformat()

    def tearDown(self):
        self.device.close()
        self.sync.stop()
        shutil.rmtree(self.dir, ignore_errors=True)

    def fill_server(self):
        name = self.device.media.write_data("picture.png", b"not really a picture")
        for i in range(3):
            n = self.device.new_note(self.device.models.by_name("Basic"))
            n["Front"], n["Back"] = "Q%d <img src='%s'>" % (i, name), "A"
            self.device.add_note(n, 1)
        auth = self.device.sync_login("me", "correct-horse", self.sync.endpoint)
        self.device.close_for_full_sync()
        self.device.full_upload_or_download(auth=auth, server_usn=None, upload=True)
        self.device.reopen(after_full_sync=True)
        self.device.sync_media(auth)
        while self.device.media_sync_status().active:
            time.sleep(0.1)

    def test_backup_can_be_restored_and_leaves_the_server_alone(self):
        self.fill_server()
        self.github.releases = {"v1.0": "something else", "anki-2020-01-01": "2020-01-01 (3 cards)"}
        backup.main()
        backup.main()  # twice on one day: replaced, not stacked
        self.assertIn("(3 cards)", self.github.releases[self.today])
        self.assertIn("v1.0", self.github.releases)
        path = os.path.join(self.dir, "restored.colpkg")
        with open(path, "wb") as f:
            f.write(self.github.files[self.today])
        self.assertEqual(backup.check(path), (3, 1))
        auth = self.device.sync_login("me", "correct-horse", self.sync.endpoint)
        out = self.device.sync_collection(auth, sync_media=False)
        self.assertEqual(out.required, out.NO_CHANGES)

    def test_media_answers_cut_short(self):
        import server
        for i in range(60):  # more than one request's worth (25 files)
            self.device.media.write_data("f%d.png" % i, b"%d" % i * 100)
        self.fill_server()
        connector = server.ConnectorServer(None, os.path.join(self.dir, "state.json"), free_port())
        proxy, requests = cloud_app.make_sync_proxy(self.sync.port, connector), []

        def cutting(h):
            if h.path.endswith("downloadFiles"):
                requests.append(h.path)
                if len(requests) in (2, 3):
                    h.send(200, b"PK cut short", ctype="application/octet-stream")
                    return
            proxy(h)

        for prefix in cloud_app.SYNC_PREFIXES:
            connector.prefix_routes[prefix] = cutting
        connector.start()
        self.addCleanup(connector.stop)
        with mock.patch.dict(os.environ, {"SYNC_URL": "http://127.0.0.1:%d/" % connector.port}):
            backup.main()
        self.assertGreater(len(requests), 3)
        path = os.path.join(self.dir, "restored.colpkg")
        with open(path, "wb") as f:
            f.write(self.github.files[self.today])
        self.assertEqual(backup.check(path), (3, 61))

    def test_shrunken_collection_deletes_nothing(self):
        self.fill_server()
        self.github.releases = {"anki-2020-01-%02d" % d: "x (5000 cards)" for d in range(1, 31)}
        with self.assertRaises(SystemExit):
            backup.main()
        self.assertEqual(len(self.github.releases), 31)

    def test_empty_server_and_public_repository_are_refused(self):
        with self.assertRaises(RuntimeError):
            backup.main()
        self.github.private = False
        with self.assertRaises(SystemExit):
            backup.main()
        self.assertEqual(self.github.releases, {})


if __name__ == "__main__":
    unittest.main()
