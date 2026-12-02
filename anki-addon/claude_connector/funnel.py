"""Find the Tailscale CLI and switch Tailscale Funnel on/off for the connector's port."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from typing import Any, Dict, List, Optional

def _candidates() -> List[str]:
    if sys.platform == "darwin":
        # Prefer the real binary: /usr/local/bin/tailscale on macOS is a shell wrapper, and killing the
        # wrapper on a timeout would leave the actual CLI running in the background.
        return ["/Applications/Tailscale.app/Contents/MacOS/Tailscale",
                "/opt/homebrew/bin/tailscale", "/usr/local/bin/tailscale"]
    if sys.platform == "win32":
        roots = [os.environ.get(k) for k in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)")]
        roots += [r"C:\Program Files", r"C:\Program Files (x86)"]
        return [os.path.join(r, "Tailscale", "tailscale.exe") for r in roots if r]
    return ["/usr/bin/tailscale", "/usr/local/bin/tailscale", "/usr/sbin/tailscale", "/snap/bin/tailscale"]


CANDIDATES = _candidates()

# Shown when Linux refuses to let a normal user change Tailscale's serve/funnel settings.
LINUX_OPERATOR_CMD = "sudo tailscale set --operator=$USER"


def cli() -> Optional[str]:
    found = next((p for p in CANDIDATES if os.path.isfile(p)), None)
    return found or shutil.which("tailscale")


def in_flatpak() -> bool:
    return os.path.exists("/.flatpak-info")


def _run(args: List[str], timeout: float = 20) -> subprocess.CompletedProcess:
    exe = cli()
    if not exe:
        raise FileNotFoundError("Tailscale is not installed")
    flags = 0x08000000 if sys.platform == "win32" else 0  # CREATE_NO_WINDOW: no console flashing up
    return subprocess.run([exe] + args, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          stdin=subprocess.DEVNULL, timeout=timeout, creationflags=flags)


def _decode(x: Any) -> str:
    return x.decode("utf-8", "replace") if isinstance(x, bytes) else (x or "")


def needs_operator(text: str) -> bool:
    """Linux: tailscaled only lets root (or the configured operator) change serve/funnel settings."""
    t = text.lower()
    return "access denied" in t or "--operator" in t or "permission denied" in t


def status() -> Dict[str, Any]:
    """{'installed', 'running', 'dns_name', 'url', 'login_url'}"""
    out: Dict[str, Any] = {"installed": cli() is not None, "running": False, "dns_name": None}
    if not out["installed"]:
        return out
    try:
        p = _run(["status", "--json"], timeout=10)
        data = json.loads(p.stdout or "{}")
    except Exception as e:
        out["error"] = str(e)
        return out
    out["running"] = data.get("BackendState") == "Running"
    out["login_url"] = data.get("AuthURL") or None
    name = ((data.get("Self") or {}).get("DNSName") or "").rstrip(".")
    out["dns_name"] = name or None
    return out


def enable(port: int) -> Dict[str, Any]:
    """Publish 127.0.0.1:<port> at https://<machine>.<tailnet>.ts.net via Funnel (persists across restarts).

    The first time, Tailscale may require the owner to allow Funnel for the tailnet; it then prints
    a login.tailscale.com link, which we hand back to the UI.
    """
    try:
        p = _run(["funnel", "--bg", "--yes", str(port)], timeout=25)
        text = (p.stdout or "") + (p.stderr or "")
    except subprocess.TimeoutExpired as e:  # waiting for the owner to approve in the browser
        text = _decode(e.stdout) + _decode(e.stderr)
        p = None
    except FileNotFoundError as e:
        return {"ok": False, "message": str(e)}
    if p is not None and "unknown flag" in text and "--yes" in text:  # older CLI
        try:
            p = _run(["funnel", "--bg", str(port)], timeout=25)
            text = (p.stdout or "") + (p.stderr or "")
        except subprocess.TimeoutExpired:
            p = None
    link = re.search(r"https://login\.tailscale\.com/\S+", text)
    ok = p is not None and p.returncode == 0
    res = {"ok": ok, "approve_url": link.group(0) if link else None, "message": text.strip()[-800:]}
    if not ok and not res["approve_url"] and sys.platform.startswith("linux") and needs_operator(text):
        res["operator_cmd"] = LINUX_OPERATOR_CMD
    return res


def disable(port: int) -> Dict[str, Any]:
    try:
        p = _run(["funnel", "--https=443", "off"], timeout=15)
        if p.returncode != 0:
            p = _run(["funnel", "reset"], timeout=15)
        text = ((p.stdout or "") + (p.stderr or "")).strip()
        res = {"ok": p.returncode == 0, "message": text}
        if not res["ok"] and sys.platform.startswith("linux") and needs_operator(text):
            res["operator_cmd"] = LINUX_OPERATOR_CMD
        return res
    except Exception as e:
        return {"ok": False, "message": str(e)}


def funnel_active(port: int) -> Optional[bool]:
    try:
        p = _run(["funnel", "status", "--json"], timeout=10)
        data = json.loads(p.stdout or "{}")
    except Exception:
        return None
    blob = json.dumps(data)
    return bool(data.get("AllowFunnel")) and ("127.0.0.1:%d" % port in blob or "localhost:%d" % port in blob)
