"""Yandex Webmaster API v4 (spec 10.6): token client, verification helper, gated writes.

* The OAuth token comes ONLY from ``OMNIRANK_YANDEX_TOKEN`` and is registered with
  ``redact()`` when read. It travels in the ``Authorization: OAuth <token>`` header (never
  in a URL) and can only be sent to ``api.webmaster.yandex.net`` (host allow-list, redirects
  not followed). The scheme word ``OAuth`` is UNVERIFIED for this API; see constants.py.
* Reads: user id, host list, host summary, verification status, user-added sitemaps.
* Writes (add host, start verification, add sitemap) are ``WriteAction``s for
  ``confirm_and_run``: printed exactly, dry run unless ``--send``, y/N or ``--yes``, logged
  before sending, never retried. Only methods on Yandex's official reference are used.
* The verification helper prints where to put the code (meta tag, HTML file, DNS TXT). It
  never says a site is verified: it only quotes the state Yandex reports.
* Everything a server returns is treated as untrusted: shapes are checked, strings are
  stripped of control characters and truncated, ids are validated before they are put in a URL.
"""
from __future__ import annotations

import os
import re
from urllib.parse import urlsplit

from .confirm import WriteAction
from .constants import (
    YANDEX_AUTH_SCHEME,
    YANDEX_BASE,
    YANDEX_FILE_PREFIX,
    YANDEX_HOSTS,
    YANDEX_META_NAME,
    YANDEX_SITEMAPS_PAGE,
    YANDEX_SOURCE,
    YANDEX_TXT_PREFIX,
    YANDEX_VERIFICATION_STATES,
    YANDEX_VERIFICATION_TYPES,
)
from .http import ApiClient
from .secrets import redact, register_secret

ENV_YANDEX_TOKEN = "OMNIRANK_YANDEX_TOKEN"
MAX_SITEMAP_PAGES = 50
MAX_HOSTS = 10_000
MAX_FIELD = 2_000
PLACEHOLDER_USER = "<user-id>"
_CONTROL = re.compile(r"[\x00-\x20\x7f-\x9f]")
_STRIP = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_HOST_ID = re.compile(r"(https?):([a-z0-9](?:[a-z0-9.-]{0,250}[a-z0-9])?):([0-9]{1,5})\Z",
                      re.ASCII)
_ASCII_HOST = re.compile(r"[a-z0-9](?:[a-z0-9.-]{0,250}[a-z0-9])?\Z", re.ASCII)
_CODE = re.compile(r"[A-Za-z0-9]{8,64}\Z", re.ASCII)
_USER = re.compile(r"[0-9]{1,18}\Z", re.ASCII)
PROBLEM_LEVELS = ("FATAL", "CRITICAL", "POSSIBLE_PROBLEM", "RECOMMENDATION")
AUTH_HINT = (f"check the token in {ENV_YANDEX_TOKEN} (an OAuth token with the Yandex Webmaster "
             "permissions, https://yandex.com/dev/webmaster/doc/en/tasks/how-to-get-oauth) "
             "and that the user id belongs to the token's owner")


class YandexError(Exception):
    def __init__(self, message: str):
        super().__init__(redact(message))


def _clean(value: object, limit: int = MAX_FIELD) -> str | None:
    return _STRIP.sub("?", value)[:limit] if isinstance(value, str) else None


def _count(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def token_from_env() -> str:
    token = os.environ.get(ENV_YANDEX_TOKEN, "").strip()
    if not token:
        raise YandexError(f"no Yandex OAuth token: set {ENV_YANDEX_TOKEN} (see "
                          "docs/connect/yandex.md). It is read from the environment only and "
                          "never written anywhere.")
    register_secret(token)
    return token


def make_client(token: str, **kw) -> YandexClient:
    register_secret(token)
    return YandexClient(ApiClient(lambda: token, allowed_hosts=YANDEX_HOSTS,
                                  auth_scheme=YANDEX_AUTH_SCHEME, auth_hint=AUTH_HINT, **kw))


# --- validators -------------------------------------------------------------------------------

def validate_user_id(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int | str):
        raise YandexError("the user id must be a whole number (it comes from GET /v4/user)")
    text = str(value)
    if not _USER.match(text):
        raise YandexError(f"{text[:30]!r} is not a Yandex user id (digits only)")
    return int(text)


def validate_host_id(host_id: object) -> str:
    m = _HOST_ID.match(host_id) if isinstance(host_id, str) else None
    if not m or not 1 <= int(m.group(3)) <= 65535:
        raise YandexError(f"{str(host_id)[:80]!r} is not a Yandex host id; it looks like "
                          "https:example.com:443 (list them with `connect yandex hosts`)")
    return host_id


def _idna_host(host: str) -> str:
    try:
        ascii_host = host.encode("idna").decode("ascii").lower()
    except UnicodeError:
        raise YandexError(f"{host[:80]!r} is not a valid host name") from None
    if not _ASCII_HOST.match(ascii_host):
        raise YandexError(f"{host[:80]!r} is not a valid host name")
    return ascii_host


def validate_host_url(url: object) -> str:
    """``scheme://host[:port]`` for the add-site call: no user info, path, query or fragment."""
    if not isinstance(url, str) or not url or len(url) > 300 or _CONTROL.search(url):
        raise YandexError(f"{str(url)[:80]!r} is not a site URL like https://example.com")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise YandexError(f"{url[:80]!r} is not a site URL like https://example.com") from None
    if (parts.scheme not in ("http", "https") or not parts.hostname or "@" in parts.netloc
            or parts.path not in ("", "/") or parts.query or parts.fragment
            or (port is not None and not 1 <= port <= 65535)):
        raise YandexError(f"{url[:80]!r} is not a site URL like https://example.com "
                          "(http or https, a host, optional port, no path)")
    host = _idna_host(parts.hostname)
    return f"{parts.scheme}://{host}" + (f":{port}" if port is not None else "")


def _split_host_id(host_id: str) -> tuple[str, str, int]:
    scheme, host, port = validate_host_id(host_id).split(":")
    return scheme, host, int(port)


def validate_sitemap_url(host_id: str, url: object) -> str:
    scheme, host, port = _split_host_id(host_id)
    if not isinstance(url, str) or not url or len(url) > 2048 or _CONTROL.search(url):
        raise YandexError(f"{str(url)[:80]!r} is not a sitemap URL on {host}")
    try:
        parts = urlsplit(url)
        uport = parts.port
    except ValueError:
        raise YandexError(f"{url[:80]!r} is not a sitemap URL on {host}") from None
    default = 443 if parts.scheme == "https" else 80
    if (parts.scheme != scheme or not parts.hostname or "@" in parts.netloc
            or _idna_host(parts.hostname) != host or (uport or default) != port):
        raise YandexError(f"{url[:120]!r} is not on the host {host_id}: the sitemap must use "
                          f"the same scheme, host and port; nothing was sent")
    return url


# --- client -----------------------------------------------------------------------------------

def _hosts_path(user_id: int, host_id: str | None = None) -> str:
    base = f"{YANDEX_BASE}/user/{validate_user_id(user_id)}/hosts"
    return base if host_id is None else f"{base}/{validate_host_id(host_id)}"


class YandexClient:
    def __init__(self, api: ApiClient):
        self.api = api

    def user_id(self) -> int:
        value = self.api.request("GET", f"{YANDEX_BASE}/user").get("user_id")
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise YandexError(f"the /user response has no usable user_id ({YANDEX_SOURCE})")
        return value

    def hosts(self, user_id: int) -> list[dict]:
        data = self.api.request("GET", _hosts_path(user_id))
        raw = data.get("hosts")
        if not isinstance(raw, list):
            raise YandexError("the hosts response has no 'hosts' list")
        out = []
        for item in raw[:MAX_HOSTS]:
            if not isinstance(item, dict) or not isinstance(item.get("verified"), bool):
                continue
            try:
                hid = validate_host_id(item.get("host_id"))
            except YandexError:
                continue
            mirror = item.get("main_mirror")
            mirror_id = None
            if isinstance(mirror, dict):
                try:
                    mirror_id = validate_host_id(mirror.get("host_id"))
                except YandexError:
                    mirror_id = None
            out.append({"host_id": hid, "url": _clean(item.get("ascii_host_url")),
                        "verified": item["verified"], "main_mirror": mirror_id})
        return out

    def summary(self, user_id: int, host_id: str) -> dict:
        data = self.api.request("GET", _hosts_path(user_id, host_id) + "/summary")
        problems = data.get("site_problems")
        shown = {}
        if isinstance(problems, dict):
            for level in PROBLEM_LEVELS:
                n = _count(problems.get(level))
                if n is not None:
                    shown[level] = n
        return {"sqi": _count(data.get("sqi")),
                "excluded_pages": _count(data.get("excluded_pages_count")),
                "searchable_pages": _count(data.get("searchable_pages_count")),
                "problems": shown}

    def verification(self, user_id: int, host_id: str) -> dict:
        data = self.api.request("GET", _hosts_path(user_id, host_id) + "/verification")
        code = data.get("verification_uin")
        state = data.get("verification_state")
        vtype = data.get("verification_type")
        info = data.get("fail_info")
        applicable = data.get("applicable_verifiers")
        return {
            "code": code if isinstance(code, str) and _CODE.match(code) else None,
            "state": state if state in YANDEX_VERIFICATION_STATES else None,
            "type": _clean(vtype, 40),
            "checked_at": _clean(data.get("latest_verification_time"), 60),
            "fail_reason": _clean(info.get("reason"), 80) if isinstance(info, dict) else None,
            "fail_message": _clean(info.get("message"), 300) if isinstance(info, dict) else None,
            "applicable": [v for v in applicable if v in YANDEX_VERIFICATION_TYPES]
            if isinstance(applicable, list) else [],
        }

    def sitemaps(self, user_id: int, host_id: str) -> dict:
        path = _hosts_path(user_id, host_id) + "/user-added-sitemaps"
        out: list[dict] = []
        total: int | None = None
        offset: str | None = None
        truncated = False
        for _ in range(MAX_SITEMAP_PAGES):
            params = {"limit": YANDEX_SITEMAPS_PAGE}
            if offset is not None:
                params["offset"] = offset
            data = self.api.request("GET", path, params=params)
            raw = data.get("sitemaps")
            if not isinstance(raw, list):
                raise YandexError("the sitemaps response has no 'sitemaps' list")
            total = _count(data.get("count")) if total is None else total
            last = None
            for item in raw:
                sid = _clean(item.get("sitemap_id"), 200) if isinstance(item, dict) else None
                if not sid:
                    continue
                last = sid
                out.append({"sitemap_id": sid, "url": _clean(item.get("sitemap_url")),
                            "added": _clean(item.get("added_date"), 60)})
            if len(raw) < YANDEX_SITEMAPS_PAGE or (total is not None and len(out) >= total):
                return {"sitemaps": out, "count": total, "truncated": False}
            if last is None or last == offset:
                truncated = True
                break
            offset = last
        else:
            truncated = True
        return {"sitemaps": out, "count": total, "truncated": truncated}


# --- writes -----------------------------------------------------------------------------------

def _user(user_id: int | None) -> str:
    return PLACEHOLDER_USER if user_id is None else str(validate_user_id(user_id))


def add_host_action(user_id: int | None, host_url: str) -> WriteAction:
    url = validate_host_url(host_url)
    return WriteAction(
        connector="yandex", action="host.add", method="POST",
        url=f"{YANDEX_BASE}/user/{_user(user_id)}/hosts",
        summary=f"Add the site {url} to your Yandex Webmaster account (does not verify it)",
        body={"host_url": url})


def verify_action(user_id: int | None, host_id: str, method: str) -> WriteAction:
    validate_host_id(host_id)
    if method not in YANDEX_VERIFICATION_TYPES:
        raise YandexError(f"verification method must be one of "
                          f"{', '.join(YANDEX_VERIFICATION_TYPES)}")
    return WriteAction(
        connector="yandex", action="host.verify", method="POST",
        url=(f"{YANDEX_BASE}/user/{_user(user_id)}/hosts/{host_id}/verification"
             f"?verification_type={method}"),
        summary=(f"Ask Yandex to check {host_id} using {method} (place the code first; Yandex "
                 "decides the result, which can take time)"))


def add_sitemap_action(user_id: int | None, host_id: str, sitemap_url: str) -> WriteAction:
    url = validate_sitemap_url(host_id, sitemap_url)
    return WriteAction(
        connector="yandex", action="sitemap.add", method="POST",
        url=f"{YANDEX_BASE}/user/{_user(user_id)}/hosts/{host_id}/user-added-sitemaps",
        summary=f"Add the sitemap {url} to {host_id} in Yandex Webmaster",
        body={"url": url})


def execute(client: YandexClient, action: WriteAction) -> dict:
    if PLACEHOLDER_USER in action.url:
        raise YandexError("the user id is still a placeholder; nothing was sent")
    data = client.api.request(action.method, action.url, json_body=action.body, max_retries=0)
    if action.action == "host.add":
        try:
            return {"host_id": validate_host_id(data.get("host_id"))}
        except YandexError:
            return {}
    if action.action == "sitemap.add":
        sid = _clean(data.get("sitemap_id"), 200)
        return {"sitemap_id": sid} if sid else {}
    state = data.get("verification_state")
    return {"state": state} if state in YANDEX_VERIFICATION_STATES else {}


# --- verification helper ----------------------------------------------------------------------

def verification_instructions(code: str, site: str) -> str:
    if not isinstance(code, str) or not _CODE.match(code):
        raise YandexError("Yandex returned a verification code of an unexpected shape; "
                          "not printing it as markup. Read it in Yandex Webmaster instead.")
    return "\n".join([
        f"Yandex verification for {site}. Pick ONE method, place it, then ask Yandex to check:",
        "",
        "  1. Meta tag: put this inside <head> of the home page:",
        f'       <meta name="{YANDEX_META_NAME}" content="{code}" />',
        "  2. HTML file: create this file in the site root, served with HTTP 200 and with",
        "     nothing else in it:",
        f"       {YANDEX_FILE_PREFIX}{code}.html",
        "       <html>",
        "           <head>",
        '               <meta http-equiv="Content-Type" content="text/html; charset=UTF-8">',
        "           </head>",
        f"           <body>Verification: {code}</body>",
        "       </html>",
        ("     Compare the file name and content with what Yandex Webmaster shows for "
         "your site; Yandex's API page prints the name pattern garbled."),
        "  3. DNS: add a TXT record to the domain's DNS with the value:",
        f"       {YANDEX_TXT_PREFIX}{code}",
        "",
        ("This command does not verify anything and OmniRank cannot tell whether the code "
         "is in place. After placing it, run `omnirank connect yandex verify --host-id ID "
         "--method META_TAG|HTML_FILE|DNS` (WRITE) and then `connect yandex verification` "
         "to read the state Yandex reports. Each subdomain and each of www/non-www is a "
         "separate site for Yandex."),
        f"Source: {YANDEX_SOURCE}concepts/verification (read 2026-11-29)",
    ])


def state_line(verification: dict) -> str:
    state, vtype = verification.get("state"), verification.get("type")
    if state is None:
        return "Yandex reports no recognised verification state."
    return (f"Yandex reports verification state {state}"
            + (f" (method {vtype})" if vtype else "") + ".")
