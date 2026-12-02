"""Tests for the Tailscale helper on every OS. The 'real CLI' test only runs where Tailscale is installed."""

import json
import os
import subprocess
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "claude_connector"))
import funnel  # noqa: E402

LINUX_DENIED = ("Access denied: serve config denied\n\nUse 'sudo tailscale funnel --bg 8767'.\n"
                "To not require root, use 'sudo tailscale set --operator=$USER' once.\n")


def done(code=0, out="", err=""):
    return subprocess.CompletedProcess([], code, out, err)


class FunnelTest(unittest.TestCase):
    def test_candidates_match_this_os(self):
        c = funnel._candidates()
        self.assertTrue(c)
        if sys.platform == "win32":
            self.assertTrue(all(p.lower().endswith("tailscale.exe") for p in c))
        elif sys.platform == "darwin":
            self.assertEqual(c[0], "/Applications/Tailscale.app/Contents/MacOS/Tailscale")
        else:
            self.assertIn("/usr/bin/tailscale", c)

    def test_linux_operator_hint(self):
        with mock.patch.object(funnel, "_run", return_value=done(1, "", LINUX_DENIED)), \
                mock.patch.object(funnel.sys, "platform", "linux"):
            res = funnel.enable(8767)
        self.assertFalse(res["ok"])
        self.assertEqual(res["operator_cmd"], "sudo tailscale set --operator=$USER")

    def test_approve_link_is_returned(self):
        out = "Funnel is not enabled on your tailnet.\nTo enable, visit:\n\n https://login.tailscale.com/f/funnel?node=abc\n"
        with mock.patch.object(funnel, "_run", side_effect=subprocess.TimeoutExpired([], 25, out.encode(), b"")):
            res = funnel.enable(8767)
        self.assertEqual(res["approve_url"], "https://login.tailscale.com/f/funnel?node=abc")
        self.assertNotIn("operator_cmd", res)

    def test_enable_ok(self):
        with mock.patch.object(funnel, "_run", return_value=done(0, "Available on the internet")):
            self.assertTrue(funnel.enable(8767)["ok"])

    def test_status_parsing(self):
        data = {"BackendState": "Running", "Self": {"DNSName": "pc.tail1234.ts.net."}}
        with mock.patch.object(funnel, "cli", return_value="tailscale"), \
                mock.patch.object(funnel, "_run", return_value=done(0, json.dumps(data))):
            st = funnel.status()
        self.assertEqual((st["running"], st["dns_name"]), (True, "pc.tail1234.ts.net"))

    def test_funnel_active(self):
        data = {"AllowFunnel": {"pc.ts.net:443": True},
                "Web": {"pc.ts.net:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8767"}}}}}
        with mock.patch.object(funnel, "_run", return_value=done(0, json.dumps(data))):
            self.assertTrue(funnel.funnel_active(8767))
            self.assertFalse(funnel.funnel_active(9999))

    @unittest.skipUnless(funnel.cli(), "Tailscale not installed here")
    def test_real_cli_runs(self):
        # On CI Tailscale is installed but not signed in: the CLI must run and report that cleanly.
        st = funnel.status()
        self.assertTrue(st["installed"])
        self.assertNotIn("error", st, st)


if __name__ == "__main__":
    unittest.main()
