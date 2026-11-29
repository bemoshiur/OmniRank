"""SERP data for a brief: an offline JSON file (the tested path) or a BYOK provider call.

Accepted file shapes (auto-detected):

* Serper.dev search response: ``organic[].link``, ``peopleAlsoAsk[].question``,
  ``searchParameters.q``;
* DataForSEO ``serp/google/organic/live/advanced`` response: ``tasks[0].result[0].items[]``
  with ``type == "organic"`` (``url``) and ``type == "people_also_ask"`` (its
  ``items[].title`` are the questions; that element shape is UNVERIFIED);
* OmniRank's own shape: ``{"query": str, "results": [{"url": ...}], "questions": [str]}``.

Everything in a SERP payload is untrusted: only http(s) URLs without user info are kept,
de-duplicated, capped at ``MAX_RESULTS``; questions are strings with control characters
removed, cut at ``MAX_QUESTION_CHARS``. Titles and snippets are NOT kept (they are
competitor text; a brief never reproduces it).

Provider calls go through ``connect.http.ApiClient`` with an exact host allow-list, the key
in a header (never the URL), no redirects, no retries (a paid call is sent once) and a
response size cap. Every credential is registered with ``redact()``.
"""
from __future__ import annotations

import base64
import json
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from ..connect.http import ApiClient
from ..connect.secrets import register_secret
from . import constants as C
from .text import clean

MAX_SERP_FILE_BYTES = 5_000_000
MAX_RESULTS = 100
MAX_QUESTIONS = 20
MAX_QUESTION_CHARS = 300
MAX_URL_CHARS = 2048
MAX_QUERY_CHARS = 300
MAX_RESPONSE_BYTES = 5_000_000


class SerpError(Exception):
    pass


@dataclass(frozen=True)
class SerpResult:
    rank: int
    url: str


@dataclass
class SerpData:
    query: str
    provider: str
    results: list[SerpResult] = field(default_factory=list)
    questions: list[str] = field(default_factory=list)
    raw: dict | None = field(default=None, repr=False)   # the provider response, for audit


def _url_ok(value: object) -> str | None:
    if not isinstance(value, str) or not 1 <= len(value) <= MAX_URL_CHARS:
        return None
    # No controls, spaces, bidi/format characters (U+200B-F, U+202A-E, U+2066-9, U+061C,
    # U+FEFF ...); ZWJ/ZWNJ are allowed in words, never in URLs.
    if any(ord(c) <= 0x20 or unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp", "Zs")
           for c in value):
        return None
    try:
        parts = urlsplit(value)
        parts.port                                     # noqa: B018 - raises on a bad port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        return None
    return value


def _question(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = clean(value)[:MAX_QUESTION_CHARS]
    return text or None


def _build(query: object, provider: str, urls: list[object], questions: list[object]) -> SerpData:
    if not isinstance(query, str):
        raise SerpError("the SERP data has no query string")
    data = SerpData(clean(query)[:MAX_QUERY_CHARS], provider)
    seen: set[str] = set()
    for raw in urls:
        url = _url_ok(raw)
        if url is None or url in seen:
            continue
        seen.add(url)
        data.results.append(SerpResult(len(data.results) + 1, url))
        if len(data.results) >= MAX_RESULTS:
            break
    for raw in questions:
        q = _question(raw)
        if q and q not in data.questions:
            data.questions.append(q)
        if len(data.questions) >= MAX_QUESTIONS:
            break
    return data


def _list(value: object, what: str) -> list:
    if value is None:
        return []
    if not isinstance(value, list):
        raise SerpError(f"{what} must be a list")
    return value


def parse_serper(obj: dict, fallback_query: str | None = None) -> SerpData:
    if not isinstance(obj, dict):
        raise SerpError("the Serper response must be a JSON object")
    organic = _list(obj.get("organic"), "organic")
    paa = _list(obj.get("peopleAlsoAsk"), "peopleAlsoAsk")
    params = obj.get("searchParameters")
    query = params.get("q") if isinstance(params, dict) else None
    if not (isinstance(query, str) and query.strip()) and fallback_query is not None:
        query = fallback_query
    return _build(query, "serper",
                  [o.get("link") for o in organic if isinstance(o, dict)],
                  [p.get("question") for p in paa if isinstance(p, dict)])


def _dfs_result(obj: dict) -> dict:
    tasks = _list(obj.get("tasks"), "tasks")
    if not tasks or not isinstance(tasks[0], dict):
        raise SerpError("the DataForSEO response has no task")
    task = tasks[0]
    status = task.get("status_code")
    if status is not None and status != C.DATAFORSEO_OK:
        msg = task.get("status_message")
        raise SerpError(f"DataForSEO task status {status}"
                        + (f": {clean(msg)[:200]}" if isinstance(msg, str) else ""))
    results = _list(task.get("result"), "tasks[0].result")
    if not results or not isinstance(results[0], dict):
        raise SerpError("the DataForSEO task has no result")
    return results[0]


def parse_dataforseo(obj: dict, fallback_query: str | None = None) -> SerpData:
    if not isinstance(obj, dict):
        raise SerpError("the DataForSEO response must be a JSON object")
    status = obj.get("status_code")
    if status is not None and status != C.DATAFORSEO_OK:
        raise SerpError(f"DataForSEO status {str(status)[:20]}")
    result = _dfs_result(obj)
    items = _list(result.get("items"), "items")
    urls, questions = [], []
    for item in items:
        if not isinstance(item, dict):
            continue
        if item.get("type") == "organic":
            urls.append(item.get("url"))
        elif item.get("type") == "people_also_ask":
            for el in _list(item.get("items"), "people_also_ask.items"):
                if isinstance(el, dict):
                    questions.append(el.get("title"))
    keyword = result.get("keyword")
    if not (isinstance(keyword, str) and keyword.strip()) and fallback_query is not None:
        keyword = fallback_query
    return _build(keyword, "dataforseo", urls, questions)


def parse_generic(obj: dict) -> SerpData:
    results = _list(obj.get("results"), "results")
    return _build(obj.get("query"), "file",
                  [r.get("url") for r in results if isinstance(r, dict)],
                  _list(obj.get("questions"), "questions"))


def parse_payload(obj: object) -> SerpData:
    if not isinstance(obj, dict):
        raise SerpError("the SERP data must be a JSON object")
    if "tasks" in obj:
        return parse_dataforseo(obj)
    if "organic" in obj or "searchParameters" in obj:
        return parse_serper(obj)
    if "results" in obj or "query" in obj:
        return parse_generic(obj)
    raise SerpError("unrecognised SERP data (expected a Serper, DataForSEO or "
                    "{query, results, questions} object)")


def load_serp_file(path: str | Path) -> SerpData:
    p = Path(path)
    try:
        size = p.stat().st_size
        if size > MAX_SERP_FILE_BYTES:
            raise SerpError(f"{p.name} is larger than {MAX_SERP_FILE_BYTES} bytes")
        raw = p.read_bytes()
    except OSError as exc:
        raise SerpError(f"cannot read the SERP file: {exc.strerror or exc}") from None
    try:
        obj = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise SerpError(f"{p.name} is not valid UTF-8 JSON") from None
    return parse_payload(obj)


# --- BYOK providers -------------------------------------------------------------------------

def split_credentials(value: str) -> tuple[str, str]:
    login, sep, password = value.partition(":")
    if not sep or not login or not password:
        raise SerpError("DataForSEO credentials must be 'login:password'")
    return login, password


def serper_client(key: str, *, http=None) -> ApiClient:
    register_secret(key)
    return ApiClient(None, http=http, allowed_hosts=[C.SERPER_HOST], max_retries=0,
                     max_bytes=MAX_RESPONSE_BYTES,
                     header_credential=("X-API-KEY", lambda: key),
                     auth_hint="check the Serper API key")


def request_serper(query: str, *, key: str, num: int, gl: str | None = None,
                   hl: str | None = None, http=None) -> dict:
    """The paid call; returns the raw response so it can be saved BEFORE parsing."""
    body: dict = {"q": query, "num": num}
    if gl:
        body["gl"] = gl
    if hl:
        body["hl"] = hl
    return serper_client(key, http=http).request("POST", C.SERPER_URL, json_body=body)


def fetch_serper(query: str, *, key: str, num: int, gl: str | None = None,
                 hl: str | None = None, http=None) -> SerpData:
    raw = request_serper(query, key=key, num=num, gl=gl, hl=hl, http=http)
    data = parse_serper(raw, fallback_query=query)
    data.raw = raw
    return data


def dataforseo_client(login: str, password: str, *, http=None) -> ApiClient:
    register_secret(password)
    token = base64.b64encode(f"{login}:{password}".encode()).decode("ascii")
    register_secret(token)
    return ApiClient(lambda: token, auth_scheme="Basic", http=http,
                     allowed_hosts=[C.DATAFORSEO_HOST], max_retries=0,
                     max_bytes=MAX_RESPONSE_BYTES,
                     auth_hint="check the DataForSEO API login and password")


def request_dataforseo(query: str, *, login: str, password: str, depth: int,
                       location_code: int = C.DATAFORSEO_DEFAULT_LOCATION,
                       language_code: str = "en", http=None) -> dict:
    """The paid call; returns the raw response so it can be saved BEFORE parsing."""
    body = [{"keyword": query, "location_code": location_code,
             "language_code": language_code, "depth": depth}]
    return dataforseo_client(login, password, http=http).request("POST", C.DATAFORSEO_URL,
                                                                 json_body=body)


def fetch_dataforseo(query: str, *, login: str, password: str, depth: int,
                     location_code: int = C.DATAFORSEO_DEFAULT_LOCATION,
                     language_code: str = "en", http=None) -> SerpData:
    raw = request_dataforseo(query, login=login, password=password, depth=depth,
                             location_code=location_code, language_code=language_code,
                             http=http)
    data = parse_dataforseo(raw, fallback_query=query)
    data.raw = raw
    return data
