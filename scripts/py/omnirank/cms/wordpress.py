"""WordPress REST connector core (spec B12): site URL, credentials, the HTTP client, SEO
plugin detection and READ.

Safety contract (plan task `wordpress`):

* HTTPS only, the site's exact host only: the shared ``connect.http.ApiClient`` is built with
  ``allowed_hosts={site host}``, never follows redirects, caps every request's total time and
  response size, and refuses any other URL BEFORE the credential is read.
* Credentials come from the environment only (``OMNIRANK_WP_USER`` and
  ``OMNIRANK_WP_APP_PASSWORD``, a WordPress Application Password), go only in the
  ``Authorization: Basic`` header, never in a URL, and are registered with ``redact()``
  (the password, the password without spaces and the Basic token).
* Responses are untrusted: lists and items are type-checked, links off the site are ignored,
  over-long values are not shown, control characters are stripped before printing.
* Writes are never made here; see ``wordpress_apply``. Only the detected SEO plugin's title,
  description and canonical fields can ever be written, and only when the site itself
  exposes them for REST writes. Robots/noindex and schema are read, never written.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from urllib.parse import urlsplit

from ..connect.confirm import UNSAFE_TEXT
from ..connect.http import ApiClient, ApiError, _Resp
from ..connect.secrets import env_secret, redact, register_secret

ENV_USER = "OMNIRANK_WP_USER"
ENV_APP_PASSWORD = "OMNIRANK_WP_APP_PASSWORD"
CHECKED_ON = "2026-11-29"

POST_TYPES = ("posts", "pages")
FIELDS = ("canonical", "description", "title")
PER_PAGE = 100
MAX_ITEMS_HARD = 10_000
MAX_RESPONSE_BYTES = 8_000_000
MAX_VALUE_CHARS = 10_000
MAX_FIELD_CHARS = {"title": 300, "description": 1000, "canonical": 2000}
READ_INTERVAL = 0.2           # seconds between requests (be gentle with shared hosting)
WRITE_INTERVAL = 1.0          # seconds between writes
LIST_FIELDS = ("id,type,link,status,modified_gmt,meta,yoast_head_json,aioseo_head_json,"
               "aioseo_meta_data")

STAGING_NOTE = ("Recommendation: run this against a STAGING copy of the site first, and keep "
                "a backup (your host's or a backup plugin's) before writing to production.")
AUTH_HINT = (f"check {ENV_USER} and {ENV_APP_PASSWORD} (an Application Password from "
             "Users > Profile, WordPress 5.6+, HTTPS only), that this user may edit the "
             "content, and that no security plugin or host strips the Authorization header")

_sleep: Callable[[float], None] = time.sleep

_HOST = re.compile(r"(?=.{1,253}\Z)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
                   r"(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*", re.ASCII)
_PATH = re.compile(r"(?:/[A-Za-z0-9._~-]{1,200}){0,10}", re.ASCII)
_BAD_URL_CHARS = re.compile(r"[\x00-\x20\x7f]")
# C0/C1 controls, LRM/RLM/ALM, bidi overrides/isolates and the BOM (shared with connect):
# never echoed to a terminal. ZWJ/ZWNJ are kept: Bengali needs them.
_UNSAFE_TEXT = UNSAFE_TEXT


class WpError(Exception):
    """A refusal or failure. ``str()`` is always redacted."""

    def __init__(self, message: str, status: int | None = None):
        self.status = status
        super().__init__(redact(message))


def safe(text: object) -> str:
    """Untrusted text for a terminal: control and bidi-override characters become '?'."""
    return _UNSAFE_TEXT.sub("?", redact(text if isinstance(text, str) else str(text)))


def value_hash(value: object) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True)
                          .encode("utf-8")).hexdigest()


# --- site -----------------------------------------------------------------------------------

@dataclass(frozen=True)
class Site:
    host: str
    base: str            # https://host[/path], no trailing slash
    rest: str            # base + /wp-json


def _idna(host: str) -> str | None:
    try:
        return host.encode("idna").decode("ascii").lower()
    except (UnicodeError, ValueError):
        return None


def parse_site(url: str) -> Site:
    if not isinstance(url, str) or not url or len(url) > 300 or _BAD_URL_CHARS.search(url):
        raise WpError(f"--site {str(url)[:80]!r} is not a usable URL")
    shown = safe(url[:120])
    if "?" in url or "#" in url or "\\" in url:
        raise WpError(f"--site {shown}: give the site address without a query or fragment")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise WpError(f"--site {shown} is not a valid URL") from None
    if parts.scheme != "https":
        raise WpError(f"--site {shown}: HTTPS is required (Application Passwords are only "
                      "accepted over HTTPS, and OmniRank never sends credentials in clear)")
    if "@" in parts.netloc or port is not None:
        raise WpError(f"--site {shown}: no user name, password or port in the site URL "
                      "(credentials come from the environment; only port 443 is used)")
    host = _idna(parts.hostname or "")
    if not host or not _HOST.fullmatch(host):
        raise WpError(f"--site {shown}: not a valid host name")
    path = parts.path.rstrip("/")
    if not _PATH.fullmatch(path) or any(seg in (".", "..") for seg in path.split("/")):
        raise WpError(f"--site {shown}: the path must be plain (a WordPress installed in a "
                      "sub-directory such as /blog is fine)")
    base = f"https://{host}{path}"
    return Site(host=host, base=base, rest=f"{base}/wp-json")


def link_on_site(site: Site, link: object) -> bool:
    """An https URL on exactly the site's host (default port, no user info, no controls)."""
    if not isinstance(link, str) or len(link) > 2000 or _BAD_URL_CHARS.search(link):
        return False
    try:
        parts = urlsplit(link)
        port = parts.port
    except ValueError:
        return False
    return (parts.scheme == "https" and "@" not in parts.netloc and port in (None, 443)
            and _idna(parts.hostname or "") == site.host)


def norm_link(link: str) -> str:
    """Comparison key for a URL: lower-case host, no fragment, no trailing slash."""
    parts = urlsplit(link)
    path = parts.path.rstrip("/") or "/"
    query = f"?{parts.query}" if parts.query else ""
    return f"{parts.scheme}://{_idna(parts.hostname or '') or ''}{path}{query}"


# --- credentials ----------------------------------------------------------------------------

def load_credentials() -> str:
    """The Basic token. Every form of the secret is registered for redaction."""
    user = os.environ.get(ENV_USER, "").strip()
    password = env_secret(ENV_APP_PASSWORD)
    missing = [name for name, v in ((ENV_USER, user), (ENV_APP_PASSWORD, password)) if not v]
    if missing:
        raise WpError(f"set {' and '.join(missing)} in the environment (a WordPress user name "
                      "and an Application Password from Users > Profile); OmniRank reads "
                      "WordPress credentials from the environment only")
    if ":" in user or _BAD_URL_CHARS.sub("", user) != user.replace(" ", ""):
        raise WpError(f"{ENV_USER} contains a ':' or control characters")
    register_secret(password.replace(" ", ""))
    token = base64.b64encode(f"{user}:{password}".encode()).decode("ascii")
    register_secret(token)
    return token


# --- HTTP -----------------------------------------------------------------------------------

def _wp_error_detail(resp: _Resp) -> str:
    ctype = resp.headers.get("Content-Type", "unknown").split(";")[0].strip()[:60]
    if "json" in ctype:
        try:
            data = json.loads(resp.content)
        except (ValueError, UnicodeDecodeError):
            data = None
        if isinstance(data, dict):
            code, msg = data.get("code"), data.get("message")
            parts = [v[:300] for v in (code, msg) if isinstance(v, str)]
            if parts:
                return safe(": ".join(parts))
    return f"non-JSON {safe(ctype)} response, {len(resp.content)} bytes (body not shown)"


class _WpApi(ApiClient):
    """The shared client; WordPress answers lists with a JSON array (returned as
    ``{"_list": [...]}``) and errors as ``{"code", "message"}``."""

    def _parse(self, method: str, url: str, resp: _Resp) -> dict:
        status = resp.status_code
        if not 200 <= status < 300:
            hint = f" -- {AUTH_HINT}" if status in (401, 403) else ""
            raise ApiError(f"{method} {url} -> HTTP {status}: {_wp_error_detail(resp)}{hint}",
                           status)
        ctype = resp.headers.get("Content-Type", "").split(";")[0].strip()
        if "json" in ctype and resp.content.lstrip()[:1] == b"[":
            try:
                data = json.loads(resp.content)
            except (ValueError, UnicodeDecodeError):
                raise ApiError(f"{method} {url} -> HTTP {status}: the response is not JSON "
                               "that can be parsed (body not shown)", status) from None
            return {"_list": data}
        return super()._parse(method, url, resp)


class WpClient:
    def __init__(self, site: Site, *, http=None, sleep: Callable[[float], None] | None = None,
                 monotonic: Callable[[], float] = time.monotonic,
                 read_interval: float = READ_INTERVAL, write_interval: float = WRITE_INTERVAL):
        self.site = site
        self._sleep = sleep or (lambda s: _sleep(s))
        self._mono = monotonic
        self._last: float | None = None
        self._token: str | None = None
        self.read_interval, self.write_interval = read_interval, write_interval
        self.api = _WpApi(self._auth_token, http=http, sleep=self._sleep, monotonic=monotonic,
                          allowed_hosts=[site.host], auth_scheme="Basic", auth_hint=AUTH_HINT,
                          max_bytes=MAX_RESPONSE_BYTES, max_retries=3, max_retry_after=120.0,
                          extra_headers={"Cache-Control": "no-cache"})

    def _auth_token(self) -> str:
        if self._token is None:
            self._token = load_credentials()
        return self._token

    def _pace(self, interval: float) -> None:
        if self._last is not None:
            wait = interval - (self._mono() - self._last)
            if wait > 0:
                self._sleep(wait)

    def _call(self, method: str, url: str, interval: float, **kw) -> dict:
        self._auth_token()               # missing credentials: refused before anything is sent
        self._pace(interval)
        try:
            return self.api.request(method, url, **kw)
        except ApiError as exc:
            raise WpError(str(exc), exc.status) from None
        finally:
            self._last = self._mono()

    def item_url(self, ptype: str, pid: int) -> str:
        if ptype not in POST_TYPES or not _is_id(pid):
            raise WpError(f"refusing an unexpected item reference {ptype!r}/{pid!r}")
        return f"{self.site.rest}/wp/v2/{ptype}/{pid}"

    def index(self) -> dict:
        data = self._call("GET", f"{self.site.rest}/", self.read_interval)
        if "_list" in data:
            raise WpError("the REST index answered with a list; is this a WordPress site?")
        return data

    def list_items(self, ptype: str, max_items: int) -> tuple[list, list[str]]:
        if ptype not in POST_TYPES:
            raise WpError(f"unknown content type {ptype!r}")
        max_items = max(1, min(int(max_items), MAX_ITEMS_HARD))
        rows: list = []
        notes: list[str] = []
        page = 1
        while True:
            try:
                data = self._call("GET", f"{self.site.rest}/wp/v2/{ptype}", self.read_interval,
                                  params={"context": "edit", "status": "publish",
                                          "per_page": PER_PAGE, "page": page,
                                          "_fields": LIST_FIELDS})
            except WpError as exc:
                if page > 1 and exc.status == 400 and "rest_post_invalid_page_number" in str(exc):
                    break
                raise
            chunk = data.get("_list")
            if not isinstance(chunk, list):
                raise WpError(f"GET /wp/v2/{ptype}: expected a JSON list of items")
            rows.extend(chunk)
            if len(rows) >= max_items:
                if len(rows) > max_items or len(chunk) == PER_PAGE:
                    notes.append(f"{ptype}: stopped at the cap of {max_items} items "
                                 "(--max-items); later items were not read")
                rows = rows[:max_items]
                break
            if len(chunk) < PER_PAGE:
                break
            page += 1
        return rows, notes

    def get_item(self, ptype: str, pid: int) -> dict:
        data = self._call("GET", self.item_url(ptype, pid), self.read_interval,
                          params={"context": "edit", "_fields": LIST_FIELDS})
        if "_list" in data or data.get("id") != pid:
            raise WpError(f"GET {ptype}/{pid}: the answer is not that item")
        return data

    def update(self, ptype: str, pid: int, body: dict) -> dict:
        # A write is never retried: a 429/5xx/timeout is reported, not re-sent.
        return self._call("POST", self.item_url(ptype, pid), self.write_interval,
                          json_body=body, max_retries=0)


def _is_id(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 < value < 2**53


# --- SEO plugins ----------------------------------------------------------------------------

@dataclass(frozen=True)
class Plugin:
    name: str
    label: str
    namespace: str
    head_field: str | None
    transport: str                     # "meta" or "aioseo_meta_data"
    keys: dict                         # field -> key in the transport (None: never written)
    verification: dict


PLUGINS: dict[str, Plugin] = {
    "yoast": Plugin(
        "yoast", "Yoast SEO", "yoast/v1", "yoast_head_json", "meta",
        {"title": "_yoast_wpseo_title", "description": "_yoast_wpseo_metadesc",
         "canonical": "_yoast_wpseo_canonical"},
        {"read": "verified: yoast_head/yoast_head_json on wp/v2 objects (title, description, "
                 "canonical, robots, schema); 'The Yoast REST API is currently read-only' -- "
                 f"https://developer.yoast.com/customization/apis/rest-api/ (checked {CHECKED_ON})",
         "write": "UNVERIFIED meta key names (_yoast_wpseo_title, _yoast_wpseo_metadesc, "
                  "_yoast_wpseo_canonical) come from third-party plugin listings and support "
                  "threads, not Yoast documentation; they are protected (underscore) meta that "
                  "core REST does not write unless the site registers them. OmniRank writes a "
                  "key only when this site exposes it in the REST `meta` object."}),
    "rankmath": Plugin(
        "rankmath", "Rank Math", "rankmath/v1", None, "meta",
        {"title": "rank_math_title", "description": "rank_math_description",
         "canonical": "rank_math_canonical_url"},
        {"read": "UNVERIFIED: no documented REST read field; values are read from the REST "
                 "`meta` object only when the site registers the keys",
         "write": "UNVERIFIED: rank_math_title / rank_math_description are named by Rank Math "
                  "support staff (support.rankmath.com, checked "
                  f"{CHECKED_ON}), who also say there is no REST route to update them; "
                  "rank_math_canonical_url is from third-party sources. Written only when this "
                  "site exposes the key in the REST `meta` object."}),
    "aioseo": Plugin(
        "aioseo", "All in One SEO", "aioseo/v1", "aioseo_head_json", "aioseo_meta_data",
        {"title": "title", "description": "description", "canonical": None},
        {"read": "partly verified: aioseo_head / aioseo_head_json exist on wp/v2 objects; the "
                 "JSON key names used here (title, description, canonical_url, robots, schema) "
                 "are UNVERIFIED",
         "write": "verified: POST {\"aioseo_meta_data\": {\"title\", \"description\"}} on the "
                  "core post endpoint, Lite and Pro -- https://aioseo.com/docs/fetching-"
                  f"updating-aioseo-data-via-the-wordpress-rest-api/ (checked {CHECKED_ON}); "
                  "no other keys are documented, so canonical is never written for AIOSEO"}),
}
NAMESPACE_EVIDENCE = ("UNVERIFIED: plugin detection by REST namespace (yoast/v1, rankmath/v1, "
                      "aioseo/v1) and by the head fields above")

REGISTER_HINT = ("register it on the site with register_post_meta('<post type>', '<key>', "
                 "['show_in_rest' => true, 'single' => true, 'type' => 'string', "
                 "'auth_callback' => fn($allowed, $key, $post_id) => "
                 "current_user_can('edit_post', $post_id)]) -- see "
                 "docs/cms/wordpress.md; OmniRank does not guess")


def detect_plugins(index: dict, items: Iterable[dict] = ()) -> list[str]:
    namespaces = index.get("namespaces") if isinstance(index, dict) else None
    found = set()
    if isinstance(namespaces, list):
        for p in PLUGINS.values():
            if p.namespace in namespaces:
                found.add(p.name)
    for item in items:
        for p in PLUGINS.values():
            if p.head_field and isinstance(item.get(p.head_field), dict):
                found.add(p.name)
    return sorted(found)


def _str_or_none(value: object) -> str | None:
    if value is None:
        return ""
    if isinstance(value, str) and len(value) <= MAX_VALUE_CHARS:
        return value
    return None


def writable(item: dict, plugin: Plugin) -> dict[str, str]:
    """field -> key, for the fields this site exposes for REST writes on this item."""
    store = item.get(plugin.transport)
    if not isinstance(store, dict):
        return {}
    return {field: key for field, key in plugin.keys.items()
            if key and key in store and _str_or_none(store[key]) is not None}


def current_value(item: dict, plugin: Plugin, field: str) -> str | None:
    key = plugin.keys.get(field)
    store = item.get(plugin.transport)
    if not key or not isinstance(store, dict) or key not in store:
        return None
    return _str_or_none(store[key])


def seo_view(item: dict, plugin: Plugin | None) -> dict:
    out: dict = {"title": None, "description": None, "canonical": None, "robots": None,
                 "schema": None}
    if plugin is None:
        return out
    head = item.get(plugin.head_field) if plugin.head_field else None
    if isinstance(head, dict):
        canonical_key = "canonical" if plugin.name == "yoast" else "canonical_url"
        for field, key in (("title", "title"), ("description", "description"),
                           ("canonical", canonical_key)):
            v = head.get(key)
            out[field] = v if isinstance(v, str) and len(v) <= MAX_VALUE_CHARS else None
        robots = head.get("robots")
        if isinstance(robots, dict | str) and len(json.dumps(robots)) <= MAX_VALUE_CHARS:
            out["robots"] = robots
        schema = head.get("schema")
        if isinstance(schema, dict | list) and len(json.dumps(schema)) <= 200_000:
            out["schema"] = schema
    for field in FIELDS:
        if out[field] is None:
            v = current_value(item, plugin, field)
            if v:
                out[field] = v
    return out


def clean_item(row: object, site: Site, ptype: str) -> tuple[dict | None, str | None]:
    if not isinstance(row, dict):
        return None, f"{ptype}: skipped a list entry that is not an object"
    pid = row.get("id")
    if not _is_id(pid):
        return None, f"{ptype}: skipped an item whose id is not a positive integer"
    if not link_on_site(site, row.get("link")):
        return None, (f"{ptype}/{pid}: skipped: its link is not an https URL on "
                      f"{site.host}")
    return row, None


def read_site(client: WpClient, types: Iterable[str], *, max_items: int) -> dict:
    index = client.index()
    items: list[tuple[str, dict]] = []
    notes: list[str] = []
    for ptype in types:
        rows, more = client.list_items(ptype, max_items)
        notes.extend(more)
        for row in rows:
            item, why = clean_item(row, client.site, ptype)
            if why:
                notes.append(why)
            else:
                items.append((ptype, item))
    plugins = detect_plugins(index, (i for _, i in items))
    plugin = PLUGINS[plugins[0]] if len(plugins) == 1 else None
    if not plugins:
        notes.append("no supported SEO plugin (Yoast SEO, Rank Math, All in One SEO) was "
                     "detected; nothing can be written")
    elif plugin is None:
        notes.append(f"several SEO plugins detected ({', '.join(plugins)}); which one renders "
                     "the head is ambiguous, so nothing will be written")
    out_items = []
    for ptype, item in items:
        out_items.append({"type": ptype, "id": item["id"], "link": item["link"],
                          "modified": item.get("modified_gmt")
                          if isinstance(item.get("modified_gmt"), str) else None,
                          "seo": seo_view(item, plugin),
                          "writable": sorted(writable(item, plugin)) if plugin else []})
    if plugin and out_items and not any(i["writable"] for i in out_items):
        keys = ", ".join(k for k in plugin.keys.values() if k)
        notes.append(f"{plugin.label} is active, but this site does not expose its fields "
                     f"({keys}) for REST writes; to allow OmniRank to write them, "
                     f"{REGISTER_HINT}")
    return {"site": client.site.base, "plugins": plugins, "items": out_items, "notes": notes,
            "verification": {"plugins": {n: p.verification for n, p in PLUGINS.items()},
                             "detection": NAMESPACE_EVIDENCE}}


def format_read(data: dict) -> str:
    lines = [f"WordPress site {safe(data['site'])}",
             (f"  SEO plugin(s) detected: {', '.join(data['plugins']) or 'none'} "
              "(detection UNVERIFIED; see --json 'verification')")]
    for item in data["items"]:
        seo = item["seo"]
        lines.append(f"  {item['type']}/{item['id']}  {safe(item['link'])}")
        for field in ("title", "description", "canonical"):
            value = seo.get(field)
            shown = "(not shown: missing, too long or not a string)" if value is None \
                else json.dumps(value, ensure_ascii=False)
            lines.append(f"    {field}: {safe(shown)}")
        if seo.get("robots") is not None:
            lines.append(f"    robots: {safe(json.dumps(seo['robots'], ensure_ascii=False))}")
        lines.append(f"    schema: {'present' if seo.get('schema') else 'not exposed'}")
        lines.append(f"    writable via REST: {', '.join(item['writable']) or 'nothing'}")
    for note in data["notes"]:
        lines.append(f"  note: {safe(note)}")
    return "\n".join(lines)
