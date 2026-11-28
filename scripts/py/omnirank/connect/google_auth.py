"""Google OAuth for connectors, stdlib + httpx only.

Where an access token comes from, first match wins:

1. ``OMNIRANK_GOOGLE_ACCESS_TOKEN`` -- a short-lived token you minted yourself.
2. ``GOOGLE_APPLICATION_CREDENTIALS`` -- a JSON file OUTSIDE the project:
   ``authorized_user`` (``gcloud auth application-default login``; refreshed here) or
   ``service_account`` (an RS256-signed JWT; signing needs the optional ``cryptography``
   package, which OmniRank does not depend on -- without it the error says so).
3. The OS keychain, only when ``OMNIRANK_USE_KEYCHAIN=1``: a refresh token stored under
   service ``omnirank`` / account ``google-refresh-token``, with the Desktop OAuth client
   file named by ``OMNIRANK_GOOGLE_OAUTH_CLIENT``.
4. The token cache written by ``omnirank connect gsc login`` (Desktop OAuth client, loopback
   redirect, PKCE): ``$OMNIRANK_CONFIG_DIR`` or ``$XDG_CONFIG_HOME/omnirank`` or
   ``~/.config/omnirank``, file ``google-oauth.json``, mode 0600, directory 0700. The cache
   is refused inside the project tree and inside any git work tree (symlinks resolved), and
   a cache readable by group or others is refused on load.

The OAuth device flow is implemented but Google's device flow accepts only a short list of
scopes, which does NOT include Search Console (see ``constants.DEVICE_FLOW_ALLOWED_SCOPES``),
so asking for a Search Console scope through it is refused instead of failing at Google.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets as pysecrets
import stat
import sys
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import TextIO
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from ..fetch import USER_AGENT
from . import secrets
from .constants import (
    AUTH_ENDPOINT,
    DEVICE_CODE_ENDPOINT,
    DEVICE_FLOW_ALLOWED_SCOPES,
    DEVICE_FLOW_SOURCE,
    DEVICE_GRANT_TYPE,
    SCOPE_GA4_READONLY,
    SCOPE_GSC_WRITE,
    SCOPE_SITE_VERIFICATION,
    TOKEN_ENDPOINT,
)
from .secrets import redact

CACHE_NAME = "google-oauth.json"
MAX_CREDENTIAL_BYTES = 1_000_000
MAX_TOKEN_RESPONSE_BYTES = 1_000_000
EXPIRY_MARGIN = 60.0
JWT_LIFETIME = 3600
JWT_BEARER_GRANT = "urn:ietf:params:oauth:grant-type:jwt-bearer"
SCOPE_FLAGS = {SCOPE_GSC_WRITE: "--write-scope", SCOPE_SITE_VERIFICATION: "--verification-scope",
               SCOPE_GA4_READONLY: "--analytics-scope"}


class AuthError(Exception):
    """Authentication failed or was refused. ``str()`` is always redacted."""

    def __init__(self, message: str):
        super().__init__(redact(message))


class NoCredentials(AuthError):
    pass


# --- locations ---------------------------------------------------------------------------------

def config_dir() -> Path:
    override = os.environ.get(secrets.ENV_CONFIG_DIR, "").strip()
    if override:
        return Path(override).expanduser()
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else Path.home() / ".config"
    return base / "omnirank"


NOT_A_PATH = "<set, not a path>"
_PATHLIKE = re.compile(r"^(?:/|~|[A-Za-z]:[\\/])[^\s{}=]{0,4095}\Z")


def display_path(raw: str) -> str:
    """``raw`` when it looks like a plain absolute filesystem path, else a placeholder: an
    environment variable that holds JSON or a token instead of a path must never be echoed."""
    return raw if isinstance(raw, str) and _PATHLIKE.match(raw) else NOT_A_PATH


def _env_path(var: str) -> Path:
    raw = os.environ.get(var, "").strip()
    if display_path(raw) == NOT_A_PATH:
        secrets.register_secret(raw)
        raise AuthError(f"{var} is {NOT_A_PATH}: it must be an absolute path (or ~/...) to a "
                        "JSON file outside the project; the value is not shown")
    return Path(raw).expanduser()


def _inside(path: Path, root: Path) -> bool:
    return path.resolve().is_relative_to(root.resolve())


def _git_work_tree(path: Path) -> Path | None:
    resolved = path.resolve()
    for parent in (resolved, *resolved.parents):
        if (parent / ".git").exists():
            return parent
    return None


def _refuse_inside_project(path: Path, project_root: Path, what: str) -> None:
    if _inside(path, project_root):
        raise AuthError(f"{what} {path} is inside the project ({project_root.resolve()}); keep "
                        "credentials outside the repository (for example ~/.config/omnirank/) "
                        "so they can never be committed")


def _read_json_file(path: Path, what: str) -> dict:
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise AuthError(f"cannot read {what} {path}: {exc.strerror or exc}") from None
    if size > MAX_CREDENTIAL_BYTES:
        raise AuthError(f"{what} {path} is {size} bytes, too large to be a credential file")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        raise AuthError(f"{what} {path} is not readable JSON (content not shown)") from None
    if not isinstance(data, dict):
        raise AuthError(f"{what} {path} is not a JSON object")
    return data


def _str_fields(data: dict, names: Sequence[str], what: str) -> list[str]:
    values = []
    for name in names:
        value = data.get(name)
        if not isinstance(value, str) or not value.strip():
            raise AuthError(f"{what} has no usable {name!r} field")
        values.append(value.strip())
    return values


# --- token cache ---------------------------------------------------------------------------------

class TokenCache:
    def __init__(self, path: Path | None = None, *, project_root: str | Path):
        self.path = Path(path) if path else config_dir() / CACHE_NAME
        self.project_root = Path(project_root)

    def check_location(self) -> None:
        _refuse_inside_project(self.path, self.project_root, "the token cache")
        tree = _git_work_tree(self.path.parent)
        if tree is not None:
            raise AuthError(f"the token cache {self.path} would be inside the git work tree "
                            f"{tree}; set OMNIRANK_CONFIG_DIR to a directory outside any "
                            "repository")

    def save(self, data: dict) -> Path:
        self.check_location()
        d = self.path.parent
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(d, 0o700)
        self.check_location()           # re-check after creation (symlinks now resolvable)
        tmp = d / f".{CACHE_NAME}.{pysecrets.token_hex(8)}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                     0o600)
        try:
            os.write(fd, json.dumps(data, indent=2).encode("utf-8"))
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, self.path)
        os.chmod(self.path, 0o600)
        return self.path

    def load(self) -> dict | None:
        if not self.path.exists():
            return None
        self.check_location()
        mode = stat.S_IMODE(self.path.stat().st_mode)
        if mode & 0o077:
            raise AuthError(f"the token cache {self.path} is readable by other users (mode "
                            f"{mode:o}); run `chmod 600 {self.path}` or delete it and log in "
                            "again")
        data = _read_json_file(self.path, "the token cache")
        token = data.get("refresh_token")
        if not isinstance(token, str) or not token:
            raise AuthError(f"the token cache {self.path} has no refresh token; run "
                            "`omnirank connect gsc login` again")
        secrets.register_secret(token)
        return data

    def delete(self) -> bool:
        if self.path.is_symlink() or self.path.exists():
            self.path.unlink()
            return True
        return False


# --- token endpoint ------------------------------------------------------------------------------

def _client(http: httpx.Client | None) -> httpx.Client:
    return http or httpx.Client(timeout=30.0, follow_redirects=False,
                                headers={"User-Agent": USER_AGENT})


def _post_form(http: httpx.Client, url: str, form: dict) -> tuple[int, dict]:
    too_big = AuthError(f"{url} returned more than {MAX_TOKEN_RESPONSE_BYTES} bytes; refusing")
    try:
        with http.stream("POST", url, data=form, headers={"Accept": "application/json"}) as resp:
            status, ctype = resp.status_code, resp.headers.get("Content-Type", "unknown")
            body = bytearray()
            for chunk in resp.iter_bytes():
                body += chunk
                if len(body) > MAX_TOKEN_RESPONSE_BYTES:
                    raise too_big
    except httpx.HTTPError as exc:
        raise AuthError(f"cannot reach {url}: {type(exc).__name__}: {exc}") from None
    try:
        data = json.loads(bytes(body)) if body.strip() else None
    except (ValueError, UnicodeDecodeError):
        data = None
    if not isinstance(data, dict):
        raise AuthError(f"{url} -> HTTP {status}: not a JSON object ({ctype.split(';')[0][:60]}, "
                        f"{len(body)} bytes; body not shown)")
    return status, data


def _oauth_error(url: str, status: int, data: dict) -> AuthError:
    err = data.get("error")
    desc = data.get("error_description")
    text = err if isinstance(err, str) else json.dumps(err)[:200] if err else "unknown error"
    if isinstance(desc, str):
        text += f" ({desc[:300]})"
    hint = ""
    if err == "invalid_grant":
        hint = (" -- the refresh token was revoked or expired; log in again with "
                "`omnirank connect gsc login` (or re-run `gcloud auth application-default "
                "login`)")
    return AuthError(f"{url} -> HTTP {status}: {text}{hint}")


def _access_token(data: dict, url: str) -> tuple[str, float]:
    token = data.get("access_token")
    ttl = data.get("expires_in")
    if not isinstance(token, str) or not token:
        raise AuthError(f"{url} returned no access token")
    if isinstance(ttl, bool) or not isinstance(ttl, int) or not 0 < ttl <= 86_400:
        raise AuthError(f"{url} returned an unusable expires_in")
    secrets.register_secret(token)
    return token, float(ttl)


def _token_request(http: httpx.Client, form: dict) -> dict:
    status, data = _post_form(http, TOKEN_ENDPOINT, form)
    if status != 200 or "error" in data:
        raise _oauth_error(TOKEN_ENDPOINT, status, data)
    return data


def _refresh(http: httpx.Client, client_id: str, client_secret: str,
             refresh_token: str) -> tuple[str, float]:
    data = _token_request(http, {"grant_type": "refresh_token", "client_id": client_id,
                                 "client_secret": client_secret,
                                 "refresh_token": refresh_token})
    return _access_token(data, TOKEN_ENDPOINT)


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _load_rs256_signer() -> Callable[[str, bytes], bytes] | None:
    """An RS256 signer if the optional `cryptography` package is installed, else None."""
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding
    except ImportError:
        return None

    def sign(pem: str, data: bytes) -> bytes:
        key = serialization.load_pem_private_key(pem.encode("utf-8"), password=None)
        return key.sign(data, padding.PKCS1v15(), hashes.SHA256())

    return sign


def _service_account_token(http: httpx.Client, email: str, pem: str, scopes: Sequence[str],
                           now: Callable[[], float]) -> tuple[str, float]:
    signer = _load_rs256_signer()
    if signer is None:
        raise AuthError("service-account auth needs the optional `cryptography` package "
                        "(`pip install cryptography`); OmniRank does not depend on it. "
                        "Alternatively use `omnirank connect gsc login` or "
                        "OMNIRANK_GOOGLE_ACCESS_TOKEN.")
    iat = int(now())
    header = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode())
    claims = _b64url(json.dumps({"iss": email, "scope": " ".join(scopes), "aud": TOKEN_ENDPOINT,
                                 "iat": iat, "exp": iat + JWT_LIFETIME},
                                separators=(",", ":")).encode())
    signing_input = f"{header}.{claims}".encode("ascii")
    try:
        signature = signer(pem, signing_input)
    except Exception:  # noqa: BLE001 - never echo key material
        raise AuthError("the service-account private key could not be used to sign "
                        "(key not shown)") from None
    assertion = f"{header}.{claims}.{_b64url(signature)}"
    secrets.register_secret(assertion)
    data = _token_request(http, {"grant_type": JWT_BEARER_GRANT, "assertion": assertion})
    return _access_token(data, TOKEN_ENDPOINT)


# --- token sources -------------------------------------------------------------------------------

class TokenSource:
    def __init__(self, name: str, fetch: Callable[[], tuple[str, float]],
                 now: Callable[[], float] = time.time):
        self.name = name
        self._fetch, self._now = fetch, now
        self._token: str | None = None
        self._expires = 0.0

    def token(self) -> str:
        if self._token is None or self._now() >= self._expires - EXPIRY_MARGIN:
            token, ttl = self._fetch()
            self._token, self._expires = token, self._now() + ttl
        return self._token


def load_client_file(path: str | Path, project_root: str | Path) -> tuple[str, str]:
    """(client_id, client_secret) from a Desktop ("installed") OAuth client JSON file."""
    p = Path(path).expanduser()
    _refuse_inside_project(p, Path(project_root), "the OAuth client file")
    data = _read_json_file(p, "the OAuth client file")
    if "installed" not in data:
        kind = "a Web application client" if "web" in data else "not an OAuth client file"
        raise AuthError(f"the OAuth client file {p} is {kind}; create a Desktop app OAuth "
                        "client in Google Cloud (APIs & Services > Credentials) and download "
                        "its JSON")
    inner = data["installed"]
    if not isinstance(inner, dict):
        raise AuthError(f"the OAuth client file {p} is malformed")
    client_id, client_secret = _str_fields(inner, ("client_id", "client_secret"),
                                           "the OAuth client file")
    secrets.register_secret(client_secret)
    return client_id, client_secret


def _from_application_credentials(scopes: Sequence[str], project_root: Path,
                                  http: httpx.Client, now: Callable[[], float]) -> TokenSource:
    p = _env_path(secrets.ENV_APPLICATION_CREDENTIALS)
    _refuse_inside_project(p, project_root, "GOOGLE_APPLICATION_CREDENTIALS file")
    data = _read_json_file(p, "the GOOGLE_APPLICATION_CREDENTIALS file")
    kind = data.get("type")
    what = "the GOOGLE_APPLICATION_CREDENTIALS file"
    if kind == "authorized_user":
        cid, csecret, refresh = _str_fields(data, ("client_id", "client_secret",
                                                   "refresh_token"), what)
        secrets.register_secret(csecret)
        secrets.register_secret(refresh)
        return TokenSource("GOOGLE_APPLICATION_CREDENTIALS (authorized_user)",
                           lambda: _refresh(http, cid, csecret, refresh), now)
    if kind == "service_account":
        email, pem = _str_fields(data, ("client_email", "private_key"), what)
        secrets.register_secret(pem)
        return TokenSource("GOOGLE_APPLICATION_CREDENTIALS (service_account)",
                           lambda: _service_account_token(http, email, pem, scopes, now), now)
    raise AuthError(f"{what} has type {str(kind)[:40]!r}; expected 'authorized_user' or "
                    "'service_account'")


def resolve_token_source(scopes: Sequence[str], *, project_root: str | Path,
                         http: httpx.Client | None = None,
                         now: Callable[[], float] = time.time) -> TokenSource:
    root = Path(project_root)
    client = _client(http)
    token = secrets.env_secret(secrets.ENV_ACCESS_TOKEN)
    if token:
        return TokenSource(f"env:{secrets.ENV_ACCESS_TOKEN}", lambda: (token, float("inf")),
                           now)
    adc = os.environ.get(secrets.ENV_APPLICATION_CREDENTIALS, "").strip()
    if adc:
        return _from_application_credentials(scopes, root, client, now)
    refresh = None
    if secrets.keychain_enabled():               # opt-in, checked here and in keychain_get
        refresh = secrets.keychain_get(secrets.KEYCHAIN_SERVICE,
                                       secrets.KEYCHAIN_ACCOUNT_GOOGLE_REFRESH)
    if refresh:
        client_path = os.environ.get(secrets.ENV_OAUTH_CLIENT, "").strip()
        if client_path:
            client_path = str(_env_path(secrets.ENV_OAUTH_CLIENT))
        if not client_path:
            raise AuthError(f"a refresh token was found in the keychain but "
                            f"{secrets.ENV_OAUTH_CLIENT} (the Desktop OAuth client JSON) is "
                            "not set")
        cid, csecret = load_client_file(client_path, root)
        return TokenSource("keychain", lambda: _refresh(client, cid, csecret, refresh), now)
    cache = TokenCache(project_root=root)
    cached = cache.load()
    if cached is not None:
        granted = cached.get("scopes")
        granted = set(granted) if isinstance(granted, list) else set()
        missing = [s for s in scopes if s not in granted]
        if missing:
            flags = " ".join(sorted({SCOPE_FLAGS.get(s, s) for s in missing}))
            raise AuthError(f"the saved login does not include {', '.join(missing)}; run "
                            f"`omnirank connect gsc login {flags}` (it replaces the saved login)")
        client_path = (str(_env_path(secrets.ENV_OAUTH_CLIENT))
                       if os.environ.get(secrets.ENV_OAUTH_CLIENT, "").strip()
                       else cached.get("client_file"))
        if not isinstance(client_path, str) or not client_path:
            raise AuthError(f"the token cache {cache.path} does not name the OAuth client "
                            f"file; set {secrets.ENV_OAUTH_CLIENT} or log in again")
        cid, csecret = load_client_file(client_path, root)
        refresh_token = cached["refresh_token"]
        return TokenSource(f"token cache {cache.path}",
                           lambda: _refresh(client, cid, csecret, refresh_token), now)
    raise NoCredentials(
        "no Google credentials found. Provide one of: "
        f"{secrets.ENV_ACCESS_TOKEN} (an access token), "
        f"{secrets.ENV_APPLICATION_CREDENTIALS} (an authorized_user or service_account JSON "
        "file outside the project), the OS keychain (OMNIRANK_USE_KEYCHAIN=1), or run "
        "`omnirank connect gsc login --client-file PATH`. See docs/connect/google-cloud.md.")


def describe_credentials(project_root: str | Path) -> list[dict]:
    """What credential sources exist, for `omnirank doctor`. Names, paths and problems only."""
    root = Path(project_root)
    out: list[dict] = []
    out.append({"source": f"env:{secrets.ENV_ACCESS_TOKEN}",
                "present": bool(os.environ.get(secrets.ENV_ACCESS_TOKEN, "").strip())})
    for var, what in ((secrets.ENV_APPLICATION_CREDENTIALS, "credentials file"),
                      (secrets.ENV_OAUTH_CLIENT, "OAuth client file")):
        raw = os.environ.get(var, "").strip()
        item: dict = {"source": f"env:{var}", "present": bool(raw)}
        if raw and display_path(raw) == NOT_A_PATH:
            item["path"] = NOT_A_PATH
            item["problem"] = "set, but not an absolute file path (value not shown)"
        elif raw:
            p = Path(raw).expanduser()
            item["path"] = str(p)
            problem = None
            if not p.is_file():
                problem = "file does not exist"
            elif _inside(p, root):
                problem = "inside the project: move it outside the repository"
            elif stat.S_IMODE(p.stat().st_mode) & 0o077:
                problem = f"{what} is readable by other users; chmod 600 it"
            if problem:
                item["problem"] = problem
        out.append(item)
    out.append({"source": "keychain", "present": secrets.keychain_enabled(),
                "detail": (f"tool: {secrets.keychain_tool() or 'none found'}"
                           if secrets.keychain_enabled() else "not enabled "
                           "(OMNIRANK_USE_KEYCHAIN=1 to opt in)")})
    cache = TokenCache(project_root=root)
    item = {"source": "token cache", "present": cache.path.exists(), "path": str(cache.path)}
    if cache.path.exists():
        try:
            data = cache.load()
            item["scopes"] = data.get("scopes") if data else None
        except AuthError as exc:
            item["problem"] = str(exc)
    out.append(item)
    return out


# --- device flow ---------------------------------------------------------------------------------

def device_flow(client_id: str, client_secret: str, scopes: Sequence[str], *,
                http: httpx.Client, sleep: Callable[[float], None],
                now: Callable[[], float], out: TextIO) -> dict:
    """RFC 8628 device authorization, as Google documents it. Returns the token response."""
    unsupported = [s for s in scopes if s not in DEVICE_FLOW_ALLOWED_SCOPES]
    if unsupported:
        raise AuthError(f"Google's OAuth device flow does not accept {', '.join(unsupported)} "
                        f"(allowed scopes are listed at {DEVICE_FLOW_SOURCE}); for Search "
                        "Console use `omnirank connect gsc login` (Desktop client, loopback "
                        "redirect) instead")
    status, data = _post_form(http, DEVICE_CODE_ENDPOINT,
                              {"client_id": client_id, "scope": " ".join(scopes)})
    if status != 200 or "error" in data:
        raise _oauth_error(DEVICE_CODE_ENDPOINT, status, data)
    device_code = data.get("device_code")
    user_code = data.get("user_code")
    url = data.get("verification_url") or data.get("verification_uri")
    interval = data.get("interval", 5)
    expires_in = data.get("expires_in")
    if not (isinstance(device_code, str) and isinstance(user_code, str) and
            isinstance(url, str) and url.startswith("https://") and
            isinstance(interval, int) and not isinstance(interval, bool) and
            0 < interval <= 60 and isinstance(expires_in, int) and 0 < expires_in <= 86_400):
        raise AuthError("the device-code response is malformed (content not shown)")
    secrets.register_secret(device_code)
    print(f"Open {url} and enter the code {user_code[:40]}", file=out)
    deadline = now() + expires_in
    while True:
        if now() + interval > deadline:
            raise AuthError("the device code expired before access was granted; start again")
        sleep(interval)
        status, data = _post_form(http, TOKEN_ENDPOINT, {
            "client_id": client_id, "client_secret": client_secret,
            "device_code": device_code, "grant_type": DEVICE_GRANT_TYPE})
        err = data.get("error")
        if err == "authorization_pending":
            continue
        if err == "slow_down":
            interval += 5
            continue
        if err == "access_denied":
            raise AuthError("access was denied on the consent screen")
        if err == "expired_token":
            raise AuthError("the device code expired before access was granted; start again")
        if status != 200 or err:
            raise _oauth_error(TOKEN_ENDPOINT, status, data)
        _access_token(data, TOKEN_ENDPOINT)
        if isinstance(data.get("refresh_token"), str):
            secrets.register_secret(data["refresh_token"])
        return data


# --- loopback login (Desktop client) -------------------------------------------------------------

HANDLER_SOCKET_TIMEOUT = 10.0      # seconds a connected browser may take to send its request


class _RedirectHandler(BaseHTTPRequestHandler):
    """Handles the OAuth redirect. ``timeout`` makes a silent or half-open connection give
    up, so the login deadline is enforced; logging is suppressed because the request line
    carries the authorization code."""

    timeout = HANDLER_SOCKET_TIMEOUT

    def do_GET(self):
        query = parse_qs(urlsplit(self.path).query)
        if "code" in query or "error" in query:
            self.server.oauth_params = query
            body = b"OmniRank received the response. You can close this tab."
            self.send_response(200)
        else:
            body = b"Not found"
            self.send_response(404)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # never log: the request line carries the code
        return


def _wait_for_redirect(handle_request: Callable[[], None], get_params: Callable[[], dict | None],
                       *, now: Callable[[], float], deadline: float) -> dict:
    while True:
        params = get_params()
        if params is not None:
            return params
        if now() > deadline:
            raise AuthError("timed out waiting for the browser redirect; start again")
        handle_request()


class _LoopbackServer:
    """One-shot HTTP receiver on 127.0.0.1 for the OAuth redirect."""

    def __init__(self, timeout: float = 300.0):
        self._server = HTTPServer(("127.0.0.1", 0), _RedirectHandler)
        self._server.oauth_params = None
        self._server.timeout = 1.0         # handle_request() returns at least once a second
        self._deadline = time.monotonic() + timeout
        self.redirect_uri = f"http://127.0.0.1:{self._server.server_address[1]}/"

    def wait(self) -> dict:
        try:
            return _wait_for_redirect(self._server.handle_request,
                                      lambda: self._server.oauth_params,
                                      now=time.monotonic, deadline=self._deadline)
        finally:
            self._server.server_close()


def build_auth_url(client_id: str, redirect_uri: str, scopes: Sequence[str], state: str,
                   challenge: str) -> str:
    return AUTH_ENDPOINT + "?" + urlencode({
        "client_id": client_id, "redirect_uri": redirect_uri, "response_type": "code",
        "scope": " ".join(scopes), "state": state, "code_challenge": challenge,
        "code_challenge_method": "S256", "access_type": "offline", "prompt": "consent"})


def loopback_login(client_file: str, scopes: Sequence[str], *, project_root: str | Path,
                   http: httpx.Client | None = None,
                   receive: Callable[[str, str], dict] | None = None,
                   out: TextIO | None = None, open_browser: Callable[[str], object] | None = None,
                   timeout: float = 300.0) -> Path:
    out = out or sys.stdout
    root = Path(project_root)
    cache = TokenCache(project_root=root)
    cache.check_location()                       # refuse before the user does any work
    client_id, client_secret = load_client_file(client_file, root)
    verifier = pysecrets.token_urlsafe(64)
    secrets.register_secret(verifier)
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    state = pysecrets.token_urlsafe(24)
    if receive is None:
        server = _LoopbackServer(timeout)
        redirect_uri = server.redirect_uri
        url = build_auth_url(client_id, redirect_uri, scopes, state, challenge)
        print("Open this URL in a browser on this machine and approve access:", file=out)
        print(f"  {url}", file=out)
        if open_browser is not None:
            open_browser(url)
        params = server.wait()
    else:
        redirect_uri = "http://127.0.0.1/"
        url = build_auth_url(client_id, redirect_uri, scopes, state, challenge)
        print("Open this URL in a browser on this machine and approve access:", file=out)
        print(f"  {url}", file=out)
        params = receive(url, redirect_uri)
    if "error" in params:
        raise AuthError(f"consent was not given: {str(params['error'][0])[:60]}")
    got_state = (params.get("state") or [""])[0]
    if not hmac.compare_digest(str(got_state), state):
        raise AuthError("the redirect's state parameter does not match; refusing (possible "
                        "cross-site request forgery)")
    code = (params.get("code") or [""])[0]
    if not code:
        raise AuthError("the redirect carried no authorization code")
    secrets.register_secret(code)
    data = _token_request(_client(http), {
        "grant_type": "authorization_code", "code": code, "client_id": client_id,
        "client_secret": client_secret, "redirect_uri": redirect_uri,
        "code_verifier": verifier})
    _access_token(data, TOKEN_ENDPOINT)
    refresh = data.get("refresh_token")
    if not isinstance(refresh, str) or not refresh:
        raise AuthError("Google returned no refresh token, so the login cannot be saved; "
                        "remove OmniRank's access at https://myaccount.google.com/permissions "
                        "and log in again")
    secrets.register_secret(refresh)
    path = cache.save({"refresh_token": refresh,
                       "client_file": str(Path(client_file).expanduser().resolve()),
                       "scopes": list(scopes),
                       "created": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")})
    print(f"Saved the login to {path} (mode 0600).", file=out)
    return path
