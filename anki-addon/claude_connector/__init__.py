"""Claude Connector: study your Anki cards with Claude (including voice chat on the phone).

Starts a small MCP server inside Anki and publishes it with Tailscale Funnel.
Settings: Tools → Claude Connector…
"""

from __future__ import annotations

import os
import time
from typing import Any, Optional

from aqt import gui_hooks, mw
from aqt.qt import (QApplication, QDesktopServices, QDialog, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
                    QPushButton, Qt, QUrl, QVBoxLayout, qconnect)
from aqt.utils import tooltip

from . import funnel
from .anki_bridge import AnkiBridge
from .server import ConnectorServer

ADDON_DIR = os.path.dirname(__file__)
STATE_PATH = os.path.join(ADDON_DIR, "user_files", "state.json")  # user_files survives add-on updates
LOG_PATH = os.path.join(ADDON_DIR, "user_files", "connector.log")


def _log(msg: str) -> None:
    """Request log for troubleshooting (paths and status codes only; no tokens or card content)."""
    try:
        if os.path.exists(LOG_PATH) and os.path.getsize(LOG_PATH) > 1_000_000:
            os.replace(LOG_PATH, LOG_PATH + ".1")
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except OSError:
        pass

_server: Optional[ConnectorServer] = None
_error: Optional[str] = None


def _port() -> int:
    cfg = mw.addonManager.getConfig(__name__) or {}
    return int(cfg.get("port", 8767))


def _start() -> None:
    global _server, _error
    if _server:
        return
    try:
        _server = ConnectorServer(AnkiBridge(mw), STATE_PATH, _port(), log=_log)
        _server.start()
        _error = None
    except OSError as e:
        _server, _error = None, "Port %d is busy (%s). Change it in Tools → Add-ons → Config." % (_port(), e)
        tooltip("Claude Connector: " + _error, period=8000)


def _stop() -> None:
    global _server
    if _server:
        _server.stop()
        _server = None


class ConnectorDialog(QDialog):
    def __init__(self, parent: Any) -> None:
        super().__init__(parent)
        self.setWindowTitle("Claude Connector")
        self.setMinimumWidth(520)
        lay = QVBoxLayout(self)

        self.server_label = QLabel()
        lay.addWidget(self.server_label)

        lay.addWidget(self._heading("1. Tailscale"))
        self.ts_label = QLabel()
        self.ts_label.setWordWrap(True)
        self.ts_label.setOpenExternalLinks(True)
        lay.addWidget(self.ts_label)

        lay.addWidget(self._heading("2. Internet access (Tailscale Funnel)"))
        row = QHBoxLayout()
        self.funnel_btn = QPushButton("Turn on")
        qconnect(self.funnel_btn.clicked, self.on_funnel)
        row.addWidget(self.funnel_btn)
        row.addStretch(1)
        lay.addLayout(row)
        self.funnel_label = QLabel()  # own line, so long messages wrap inside the window
        self.funnel_label.setWordWrap(True)
        self.funnel_label.setOpenExternalLinks(True)
        lay.addWidget(self.funnel_label)

        lay.addWidget(self._heading("3. Add to Claude"))
        lay.addWidget(QLabel("claude.ai → Settings → Connectors → Add custom connector. Paste this URL:"))
        row = QHBoxLayout()
        self.url_edit = QLineEdit()
        self.url_edit.setReadOnly(True)
        copy_url = QPushButton("Copy")
        qconnect(copy_url.clicked, lambda: self._copy(self.url_edit.text(), "URL copied"))
        row.addWidget(self.url_edit, 1)
        row.addWidget(copy_url)
        lay.addLayout(row)

        lay.addWidget(QLabel("When Claude opens the login page, enter this passphrase:"))
        row = QHBoxLayout()
        self.pass_edit = QLineEdit()
        self.pass_edit.setReadOnly(True)
        self.pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
        show = QPushButton("Show")
        qconnect(show.clicked, self.toggle_pass)
        copy_pass = QPushButton("Copy")
        qconnect(copy_pass.clicked, lambda: self._copy(self.pass_edit.text(), "Passphrase copied"))
        new = QPushButton("New…")
        qconnect(new.clicked, self.on_new_passphrase)
        for w in (self.pass_edit, show, copy_pass, new):
            row.addWidget(w, 1 if w is self.pass_edit else 0)
        self.show_btn = show
        lay.addLayout(row)

        note = QLabel("Keep this computer awake and Anki open while you study. Only your Claude account "
                      "can connect, and only with the passphrase.")
        note.setWordWrap(True)
        lay.addWidget(note)

        row = QHBoxLayout()
        refresh = QPushButton("Refresh")
        qconnect(refresh.clicked, self.refresh)
        close = QPushButton("Close")
        qconnect(close.clicked, self.accept)
        row.addStretch(1)
        row.addWidget(refresh)
        row.addWidget(close)
        lay.addLayout(row)
        self.refresh()

    @staticmethod
    def _heading(text: str) -> QLabel:
        lbl = QLabel("<b>%s</b>" % text)
        lbl.setContentsMargins(0, 10, 0, 0)
        return lbl

    def _copy(self, text: str, msg: str) -> None:
        QApplication.clipboard().setText(text)
        tooltip(msg, parent=self)

    def toggle_pass(self) -> None:
        hidden = self.pass_edit.echoMode() == QLineEdit.EchoMode.Password
        self.pass_edit.setEchoMode(QLineEdit.EchoMode.Normal if hidden else QLineEdit.EchoMode.Password)
        self.show_btn.setText("Hide" if hidden else "Show")

    def refresh(self) -> None:
        port = _port()
        if _server:
            self.server_label.setText("✅ Connector running on this computer (port %d)." % port)
            self.pass_edit.setText(_server.state.data["passphrase"])
        else:
            self.server_label.setText("❌ Connector not running. %s" % (_error or ""))
        self.ts_label.setText("Checking…")
        self.funnel_btn.setEnabled(False)

        def done(fut: Any) -> None:
            try:
                st, active = fut.result()
            except Exception as e:
                st, active = {"installed": False, "error": str(e)}, None
            self._show_status(st, active)

        mw.taskman.run_in_background(lambda: (funnel.status(), funnel.funnel_active(port)), done)

    def _show_status(self, st: dict, active: Optional[bool]) -> None:
        self._active = bool(active)
        if not st.get("installed"):
            if funnel.in_flatpak():
                self.ts_label.setText("This Anki runs as a Flatpak, which cannot reach Tailscale. Please install "
                                      'Anki from <a href="https://apps.ankiweb.net">apps.ankiweb.net</a> instead.')
            else:
                self.ts_label.setText('Install Tailscale (free) from <a href="https://tailscale.com/download">'
                                      'tailscale.com/download</a>, sign in, then press Refresh.')
            self.url_edit.setText("")
            return
        if not st.get("running") or not st.get("dns_name"):
            link = st.get("login_url")
            extra = ' <a href="%s">Sign in</a>' % link if link else ""
            self.ts_label.setText("Tailscale is installed but not signed in / connected. Open the Tailscale app "
                                  "and sign in, then press Refresh." + extra)
            self.url_edit.setText("")
            return
        self.ts_label.setText("✅ Signed in as this computer: %s" % st["dns_name"])
        self.url_edit.setText("https://%s/mcp" % st["dns_name"])
        self.funnel_btn.setEnabled(True)
        self.funnel_btn.setText("Turn off" if self._active else "Turn on")
        self.funnel_label.setText("✅ Reachable from the internet." if self._active else
                                  "Off – Claude cannot reach this computer yet.")

    def on_funnel(self) -> None:
        port, turning_on = _port(), not getattr(self, "_active", False)
        self.funnel_btn.setEnabled(False)
        self.funnel_label.setText("Working…")

        def done(fut: Any) -> None:
            try:
                res = fut.result()
            except Exception as e:
                res = {"ok": False, "message": str(e)}
            if res.get("approve_url"):
                self.funnel_label.setText('Tailscale asks you to allow Funnel once: <a href="%s">open this link</a>, '
                                          'approve, then press "Turn on" again.' % res["approve_url"])
                QDesktopServices.openUrl(QUrl(res["approve_url"]))
                self.funnel_btn.setEnabled(True)
                return
            if res.get("operator_cmd"):
                self.funnel_label.setText(
                    "Linux needs a one-time permission. Open a terminal, run the command below "
                    "(it asks for your computer password), then press the button again:<br><code>%s</code>"
                    % res["operator_cmd"])
                self.funnel_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse
                                                          | Qt.TextInteractionFlag.LinksAccessibleByMouse)
                self.funnel_btn.setEnabled(True)
                return
            if not res.get("ok"):
                self.funnel_label.setText("Failed: %s" % (res.get("message") or "unknown error")[:300])
                self.funnel_btn.setEnabled(True)
                return
            self.refresh()

        work = (lambda: funnel.enable(port)) if turning_on else (lambda: funnel.disable(port))
        mw.taskman.run_in_background(work, done)

    def on_new_passphrase(self) -> None:
        if not _server:
            return
        if QMessageBox.question(self, "New passphrase",
                                "Create a new passphrase? Every connected Claude account is signed out and has "
                                "to connect again.") != QMessageBox.StandardButton.Yes:
            return
        self.pass_edit.setText(_server.state.reset_passphrase())
        tooltip("New passphrase created", parent=self)


def _open_dialog() -> None:
    ConnectorDialog(mw).exec()


def _setup_menu() -> None:
    action = mw.form.menuTools.addAction("Claude Connector…")
    qconnect(action.triggered, _open_dialog)


gui_hooks.main_window_did_init.append(_setup_menu)
gui_hooks.profile_did_open.append(_start)
gui_hooks.profile_will_close.append(_stop)
