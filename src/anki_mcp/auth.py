"""Single-user OAuth 2.1 authorization server (DCR + PKCE) with a passphrase login page.

claude.ai registers itself via Dynamic Client Registration, sends the user to /login,
the user types the passphrase once, and Claude then holds rotating access/refresh tokens.
Tokens are stored only as SHA-256 hashes in a JSON file readable by the owner only.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import json
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Any

from pydantic import AnyUrl
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

ACCESS_TTL = 60 * 60  # 1 hour
REFRESH_TTL = 90 * 24 * 60 * 60  # 90 days, rotated on every use
CODE_TTL = 5 * 60
PENDING_TTL = 10 * 60
SCOPE = "anki"

# Only Claude's hosted callback may register. Extend via ANKI_MCP_EXTRA_REDIRECTS (comma-separated).
DEFAULT_REDIRECTS = {
    "https://claude.ai/api/mcp/auth_callback",
    "https://claude.com/api/mcp/auth_callback",
}


def _h(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def hash_passphrase(passphrase: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    dk = hashlib.scrypt(passphrase.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=64 * 1024 * 1024)
    return f"scrypt${salt.hex()}${dk.hex()}"


def verify_passphrase(passphrase: str, stored: str) -> bool:
    try:
        _, salt_hex, dk_hex = stored.split("$")
    except ValueError:
        return False
    candidate = hash_passphrase(passphrase, bytes.fromhex(salt_hex)).split("$")[2]
    return hmac.compare_digest(candidate, dk_hex)


class Store:
    """Tiny JSON-file store; good enough for one user."""

    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()
        self.data: dict[str, dict[str, Any]] = {"clients": {}, "access": {}, "refresh": {}}
        if path.exists():
            self.data.update(json.loads(path.read_text()))

    def save(self) -> None:
        with self._lock:
            now = time.time()
            for kind in ("access", "refresh"):
                self.data[kind] = {k: v for k, v in self.data[kind].items() if (v.get("expires_at") or now + 1) > now}
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, indent=1))
            os.chmod(tmp, 0o600)
            tmp.replace(self.path)


class PassphraseOAuthProvider:
    def __init__(self, public_url: str, passphrase_hash: str, state_file: Path):
        self.public_url = public_url.rstrip("/")
        self.passphrase_hash = passphrase_hash
        self.store = Store(state_file)
        self.pending: dict[str, tuple[str, AuthorizationParams, float]] = {}
        self.codes: dict[str, AuthorizationCode] = {}
        self.failures: list[float] = []
        extra = {u.strip() for u in os.environ.get("ANKI_MCP_EXTRA_REDIRECTS", "").split(",") if u.strip()}
        self.allowed_redirects = DEFAULT_REDIRECTS | extra

    # ------------------------------------------------------------- clients
    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        raw = self.store.data["clients"].get(client_id)
        return OAuthClientInformationFull.model_validate(raw) if raw else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        uris = {str(u) for u in (client_info.redirect_uris or [])}
        if not uris or not uris <= self.allowed_redirects:
            raise RegistrationError(
                error="invalid_redirect_uri",
                error_description="Dieser Server akzeptiert nur Claude als Client.",
            )
        self.store.data["clients"][client_info.client_id] = client_info.model_dump(mode="json")
        self.store.save()

    # ------------------------------------------------------------- authorize
    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        now = time.time()
        self.pending = {k: v for k, v in self.pending.items() if v[2] > now}
        req_id = secrets.token_urlsafe(24)
        self.pending[req_id] = (client.client_id, params, now + PENDING_TTL)
        return f"{self.public_url}/login?req={req_id}"

    def _too_many_failures(self) -> bool:
        now = time.time()
        self.failures = [t for t in self.failures if t > now - 15 * 60]
        return len(self.failures) >= 5

    async def login_page(self, request: Request) -> Response:
        if request.method == "GET":
            req_id = request.query_params.get("req", "")
            if req_id not in self.pending:
                return HTMLResponse(_page("Link abgelaufen. Bitte die Verbindung in Claude neu starten."), 400)
            return HTMLResponse(_page(form=req_id))

        form = await request.form()
        req_id = str(form.get("req", ""))
        entry = self.pending.get(req_id)
        if not entry or entry[2] < time.time():
            return HTMLResponse(_page("Link abgelaufen. Bitte die Verbindung in Claude neu starten."), 400)
        if self._too_many_failures():
            return HTMLResponse(_page("Zu viele Fehlversuche. Bitte 15 Minuten warten."), 429)
        if not verify_passphrase(str(form.get("passphrase", "")), self.passphrase_hash):
            self.failures.append(time.time())
            return HTMLResponse(_page("Falsche Passphrase.", form=req_id), 401)

        del self.pending[req_id]
        client_id, params, _ = entry
        code = secrets.token_urlsafe(32)
        self.codes[code] = AuthorizationCode(
            code=code,
            scopes=params.scopes or [SCOPE],
            expires_at=time.time() + CODE_TTL,
            client_id=client_id,
            code_challenge=params.code_challenge,
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            resource=params.resource,
            subject="owner",
        )
        return RedirectResponse(construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state), 302)

    # ------------------------------------------------------------- codes
    async def load_authorization_code(self, client: OAuthClientInformationFull, authorization_code: str):
        code = self.codes.get(authorization_code)
        if not code or code.client_id != client.client_id or code.expires_at < time.time():
            return None
        return code

    def _issue(self, client_id: str, scopes: list[str], resource: str | None) -> OAuthToken:
        now = int(time.time())
        access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
        base = {"client_id": client_id, "scopes": scopes, "resource": resource, "subject": "owner"}
        self.store.data["access"][_h(access)] = {**base, "expires_at": now + ACCESS_TTL, "refresh": _h(refresh)}
        self.store.data["refresh"][_h(refresh)] = {**base, "expires_at": now + REFRESH_TTL}
        self.store.save()
        return OAuthToken(
            access_token=access,
            expires_in=ACCESS_TTL,
            scope=" ".join(scopes),
            refresh_token=refresh,
        )

    async def exchange_authorization_code(self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode) -> OAuthToken:
        if self.codes.pop(authorization_code.code, None) is None:
            raise TokenError(error="invalid_grant", error_description="Code bereits verwendet")
        return self._issue(client.client_id, authorization_code.scopes, authorization_code.resource)

    # ------------------------------------------------------------- refresh
    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str):
        raw = self.store.data["refresh"].get(_h(refresh_token))
        if not raw or raw["client_id"] != client.client_id or raw["expires_at"] < time.time():
            return None
        return RefreshToken(token=refresh_token, **raw)

    async def exchange_refresh_token(self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: list[str]) -> OAuthToken:
        old = _h(refresh_token.token)
        if self.store.data["refresh"].pop(old, None) is None:
            raise TokenError(error="invalid_grant", error_description="Refresh-Token ungültig")
        self.store.data["access"] = {k: v for k, v in self.store.data["access"].items() if v.get("refresh") != old}
        return self._issue(client.client_id, scopes or refresh_token.scopes, refresh_token.resource)

    # ------------------------------------------------------------- access
    async def load_access_token(self, token: str) -> AccessToken | None:
        raw = self.store.data["access"].get(_h(token))
        if not raw or raw["expires_at"] < time.time():
            return None
        fields = {k: v for k, v in raw.items() if k != "refresh"}
        return AccessToken(token=token, **fields)

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        h = _h(token.token)
        if isinstance(token, RefreshToken):
            self.store.data["refresh"].pop(h, None)
            self.store.data["access"] = {k: v for k, v in self.store.data["access"].items() if v.get("refresh") != h}
        else:
            raw = self.store.data["access"].pop(h, None)
            if raw and raw.get("refresh"):
                self.store.data["refresh"].pop(raw["refresh"], None)
        self.store.save()

    async def exchange_identity_assertion(self, client, params):  # not offered
        raise TokenError(error="unsupported_grant_type")


def _page(message: str = "", form: str | None = None) -> str:
    msg = f'<p class="msg">{html.escape(message)}</p>' if message else ""
    body = ""
    if form:
        body = f"""
<form method="post" action="/login">
  <input type="hidden" name="req" value="{html.escape(form)}">
  <label for="p">Passphrase</label>
  <input id="p" type="password" name="passphrase" autocomplete="current-password" autofocus required>
  <button type="submit">Claude Zugriff erlauben</button>
</form>"""
    return f"""<!doctype html><html lang="de"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Anki-Konnektor</title>
<style>
:root{{color-scheme:light dark}}body{{font:16px system-ui,sans-serif;max-width:26rem;margin:12vh auto;padding:0 16px}}
h1{{font-size:1.3rem}}label{{display:block;margin:1rem 0 .3rem}}input[type=password]{{width:100%;padding:.6rem;font-size:1rem;box-sizing:border-box}}
button{{margin-top:1rem;width:100%;padding:.7rem;font-size:1rem;cursor:pointer}}.msg{{color:#c33}}
</style></head><body><h1>Anki-Konnektor</h1>
<p>Claude möchte auf deine Anki-Karten zugreifen.</p>{msg}{body}</body></html>"""
