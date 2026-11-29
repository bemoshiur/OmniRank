"""The prompt set and the brand / competitor names for `omnirank track ai`.

Prompt file (JSON, UTF-8, at most ``MAX_FILE_BYTES``)::

    {"version": 1,
     "prompts": [{"id": "branded-1", "category": "branded", "text": "What is Acme?"}, ...]}

Validation is strict and fails closed: unknown keys, an unknown category, a bad id
(``[a-z0-9][a-z0-9-]{0,63}``, matched with ``fullmatch``), an empty or over-long text, a
control character other than newline/tab, a duplicate id or more than ``MAX_PROMPTS``
prompts are all errors. Prompt texts are NFC-normalized. Prompt discovery from Search
Console queries is not part of this module (backlog item 22).
"""
from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from .analysis import domain_of

CATEGORIES = ("branded", "category", "comparison", "how-to", "local")
MAX_FILE_BYTES = 1_000_000
MAX_PROMPTS = 200
MAX_TEXT = 2000
MAX_NAME = 100
MAX_ALIASES = 20
MAX_COMPETITORS = 50
MAX_DOMAINS = 20
_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u2028\u2029\u202a-\u202e\u2066-\u2069]")


class PromptError(Exception):
    pass


@dataclass(frozen=True)
class Prompt:
    id: str
    category: str
    text: str


@dataclass(frozen=True)
class BrandSpec:
    name: str
    aliases: tuple[str, ...]
    domains: tuple[str, ...]
    competitors: tuple[str, ...]

    @property
    def names(self) -> tuple[str, ...]:
        return (self.name, *self.aliases)


def _text(value: object, where: str) -> str:
    if not isinstance(value, str):
        raise PromptError(f"{where}: 'text' must be a string")
    text = unicodedata.normalize("NFC", value).strip()
    if not text:
        raise PromptError(f"{where}: 'text' is empty")
    if len(text) > MAX_TEXT:
        raise PromptError(f"{where}: 'text' is longer than {MAX_TEXT} characters")
    if _CTRL.search(text):
        raise PromptError(f"{where}: 'text' contains a control character")
    return text


def parse_prompts(data: object) -> list[Prompt]:
    if not isinstance(data, dict):
        raise PromptError("the prompt file must be a JSON object with a 'prompts' list")
    unknown = set(data) - {"version", "prompts"}
    if unknown:
        raise PromptError(f"unknown key(s) in the prompt file: {', '.join(sorted(unknown))[:200]}")
    if data.get("version", 1) != 1 or isinstance(data.get("version"), bool):
        raise PromptError("unsupported prompt file version (expected 1)")
    raw = data.get("prompts")
    if not isinstance(raw, list) or not raw:
        raise PromptError("'prompts' must be a non-empty list")
    if len(raw) > MAX_PROMPTS:
        raise PromptError(f"the prompt file may hold at most {MAX_PROMPTS} prompts")
    out: list[Prompt] = []
    seen: set[str] = set()
    for i, item in enumerate(raw):
        where = f"prompt #{i + 1}"
        if not isinstance(item, dict):
            raise PromptError(f"{where} is not an object")
        if set(item) != {"id", "category", "text"}:
            raise PromptError(f"{where} must have exactly the keys id, category and text")
        pid = item["id"]
        if not isinstance(pid, str) or not _ID.fullmatch(pid):
            raise PromptError(f"{where}: id must match [a-z0-9][a-z0-9-]{{0,63}}")
        if pid in seen:
            raise PromptError(f"{where}: duplicate id {pid!r}")
        seen.add(pid)
        if item["category"] not in CATEGORIES:
            raise PromptError(f"{where}: category must be one of {', '.join(CATEGORIES)}")
        out.append(Prompt(pid, item["category"], _text(item["text"], where)))
    return out


def load_prompts(path: str | Path) -> list[Prompt]:
    p = Path(path)
    try:
        if p.stat().st_size > MAX_FILE_BYTES:
            raise PromptError(f"{p} is larger than {MAX_FILE_BYTES} bytes")
        with open(p, "rb") as fh:
            blob = fh.read(MAX_FILE_BYTES + 1)
    except OSError as exc:
        raise PromptError(f"cannot read the prompt file {p}: {exc.strerror or exc}") from None
    if len(blob) > MAX_FILE_BYTES:
        raise PromptError(f"{p} is larger than {MAX_FILE_BYTES} bytes")
    try:
        data = json.loads(blob.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise PromptError(f"{p} is not valid UTF-8 JSON") from None
    return parse_prompts(data)


def _name(value: object, what: str) -> str:
    if not isinstance(value, str):
        raise PromptError(f"{what} must be a string")
    name = unicodedata.normalize("NFC", value).strip()
    if not name or len(name) > MAX_NAME:
        raise PromptError(f"{what} must be 1..{MAX_NAME} characters")
    if _CTRL.search(name):
        raise PromptError(f"{what} contains a control character")
    if not any(unicodedata.category(c)[0] in "LN" for c in name):
        raise PromptError(f"{what} must contain a letter or digit")
    return name


def _domain(value: object) -> str:
    if not isinstance(value, str) or "/" in value or ":" in value:
        raise PromptError("track.brandDomains entries must be bare host names like "
                          "example.com")
    host = domain_of(f"https://{value}/")
    if host is None:
        raise PromptError(f"track.brandDomains entry {str(value)[:80]!r} is not a host name")
    return host


def _str_list(value: object, what: str, limit: int) -> list:
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > limit:
        raise PromptError(f"{what} must be a list of at most {limit} strings")
    return value


def brand_from_record(b: object) -> BrandSpec:
    """A brand saved in a run manifest, validated as strictly as fresh input."""
    if not isinstance(b, dict) or set(b) - {"name", "aliases", "domains", "competitors"}:
        raise PromptError("the saved brand must be an object with name, aliases, domains "
                          "and competitors")
    name = _name(b.get("name"), "the saved brand name")
    aliases = [_name(a, "a saved brand alias")
               for a in _str_list(b.get("aliases"), "aliases", MAX_ALIASES)]
    domains = [_domain(d) for d in _str_list(b.get("domains"), "domains", MAX_DOMAINS)]
    comps = [_name(c, "a saved competitor name")
             for c in _str_list(b.get("competitors"), "competitors", MAX_COMPETITORS)]
    return BrandSpec(name, tuple(aliases), tuple(domains), tuple(comps))


def brand_from_config(raw: dict | None, *, brand: str | None = None,
                      competitors: list[str] | None = None) -> BrandSpec:
    """Brand = ``--brand`` or ``site.name``; aliases = ``site.legalName`` +
    ``track.brandAliases``; domains = host of ``site.url`` + ``track.brandDomains``;
    competitors = top-level ``competitors`` + ``--competitor``."""
    raw = raw or {}
    site = raw.get("site") or {}
    track = raw.get("track") or {}
    name_src = brand if brand is not None else site.get("name")
    if name_src is None:
        raise PromptError("no brand name: pass --brand NAME or set site.name in "
                          "omnirank.config.json")
    name = _name(name_src, "the brand name")
    aliases: list[str] = []
    for a in ([site["legalName"]] if site.get("legalName") else []) + list(
            track.get("brandAliases") or []):
        a = _name(a, "a brand alias")
        if a.casefold() != name.casefold() and a not in aliases:
            aliases.append(a)
    if len(aliases) > MAX_ALIASES:
        raise PromptError(f"at most {MAX_ALIASES} brand aliases")
    domains: list[str] = []
    if brand is None and site.get("url"):
        host = domain_of(site["url"])
        if host:
            domains.append(host)
    for d in track.get("brandDomains") or []:
        host = _domain(d)
        if host not in domains:
            domains.append(host)
    if len(domains) > MAX_DOMAINS:
        raise PromptError(f"at most {MAX_DOMAINS} brand domains")
    comps: list[str] = []
    for c in list(raw.get("competitors") or []) + list(competitors or []):
        c = _name(c, "a competitor name")
        if c.casefold() != name.casefold() and c not in comps:
            comps.append(c)
    if len(comps) > MAX_COMPETITORS:
        raise PromptError(f"at most {MAX_COMPETITORS} competitors")
    return BrandSpec(name, tuple(aliases), tuple(domains), tuple(comps))
