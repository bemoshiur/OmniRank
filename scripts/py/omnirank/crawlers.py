"""AI-crawler taxonomy by PURPOSE (training / search / user-triggered fetch), what a site's
robots.txt currently does for each category, and a robots.txt snippet built from the
owner's own per-category choices.

The table lives in ``data/ai_crawlers.json`` (dated, one source URL per entry, an explicit
``verified`` flag). ``verified: true`` means that entry was read on its official page on the
entry's ``checked_on`` date; everything else is shown as UNVERIFIED in every output form.
Vendors change tokens and behaviour, so the table is a dated snapshot, not live truth.

OmniRank never recommends allowing or blocking a category. It shows what each choice costs
and lets the owner pick, per category. Classic search crawlers (Googlebot, Bingbot,
Applebot) are ``scope: reference``: listed for context, never part of a category roll-up
and never written into a snippet, because blocking them removes the site from that search
engine, which is not an AI-crawler choice.

robots.txt is advisory: well-behaved crawlers honour it and some user-triggered fetchers
document that they may not. Verifying real crawler behaviour needs server logs: see
``omnirank logs``. Nothing here writes a file.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from importlib import resources

from .packs.model import PackError

CATEGORIES = ("training", "search", "user")
CONFIG_KEYS = {"training": "training", "search": "search", "userFetch": "user"}
CATEGORY_FINDING_SUFFIX = {"training": "training", "search": "search", "user": "user-fetch"}
VALID_CHOICES = ("allow", "block")
MAX_ROBOTS_BYTES = 500 * 1024          # RFC 9309: parse at least 500 KiB, ignore the rest
MAX_PATTERN = 4096                      # longer rule patterns are ignored

ADVISORY_NOTE = (
    "robots.txt is advisory: well-behaved crawlers honour it, some user-triggered fetchers "
    "document that they may not, and it is not access control. What crawlers really do "
    "needs server logs: `omnirank logs` counts requests by claimed user-agent, verified "
    "only against IP ranges the operator publishes if you supply them."
)
DISCLAIMER = (
    "OmniRank does not recommend allowing or blocking any category: each choice has a cost "
    "and a benefit that depend on your goals, and the choice is yours, per category. "
    + ADVISORY_NOTE
)

_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{1,40}")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_REQUIRED = ("token", "operator", "category", "purpose", "scope", "control_token",
             "honors_robots_txt", "source_url", "checked_on", "verified", "source_note")

STATE_ALLOWED, STATE_BLOCKED, STATE_PARTIAL = "allowed", "blocked", "partially"
STATE_NOT_MENTIONED, STATE_NOT_EVALUATED, STATE_NO_ROBOTS = (
    "not mentioned", "not evaluated", "no robots.txt")


class TaxonomyError(Exception):
    """The crawler table is malformed. Never swallowed: a wrong table is worse than none."""


@dataclass(frozen=True)
class Crawler:
    token: str
    operator: str
    category: str
    scope: str                   # "ai": part of the policy; "reference": context only
    control_token: bool
    purpose: str
    honors_robots_txt: str
    source_url: str
    checked_on: str | None
    verified: bool
    source_note: str
    fallback: str | None = None   # vendor-documented fallback group (labelled, not applied)

    @property
    def vendor(self) -> str:     # name used by the product pack
        return self.operator

    @property
    def source(self) -> str:
        return self.source_url

    @property
    def marker(self) -> str:
        return f"verified {self.checked_on}" if self.verified else "UNVERIFIED"


@dataclass(frozen=True)
class Taxonomy:
    checked_on: str
    note: str
    crawlers: tuple[Crawler, ...]


def parse_taxonomy(raw: object) -> Taxonomy:
    if not isinstance(raw, dict) or raw.get("schema_version") != 1:
        raise TaxonomyError("ai_crawlers.json: unsupported or missing schema_version")
    checked = raw.get("table_checked_on")
    if not isinstance(checked, str) or not _DATE.fullmatch(checked):
        raise TaxonomyError("ai_crawlers.json: table_checked_on must be YYYY-MM-DD")
    items = raw.get("crawlers")
    if not isinstance(items, list) or not items:
        raise TaxonomyError("ai_crawlers.json: no crawlers")
    out: list[Crawler] = []
    seen: set[str] = set()
    for e in items:
        if not isinstance(e, dict):
            raise TaxonomyError("ai_crawlers.json: entry is not an object")
        missing = [k for k in _REQUIRED if k not in e]
        if missing:
            raise TaxonomyError(f"entry {e.get('token')!r} is missing {missing}")
        tok = e["token"]
        if not isinstance(tok, str) or not _TOKEN.fullmatch(tok):
            raise TaxonomyError(f"invalid token {tok!r}")
        if tok.casefold() in seen:
            raise TaxonomyError(f"duplicate token {tok!r}")
        seen.add(tok.casefold())
        if e["category"] not in CATEGORIES or e["scope"] not in ("ai", "reference"):
            raise TaxonomyError(f"{tok}: bad category or scope")
        if not isinstance(e["verified"], bool) or not isinstance(e["control_token"], bool):
            raise TaxonomyError(f"{tok}: verified and control_token must be booleans")
        url = e["source_url"]
        if not isinstance(url, str) or not re.fullmatch(r"https://[^\s]+", url):
            raise TaxonomyError(f"{tok}: source_url must be an https URL")
        on = e["checked_on"]
        if e["verified"]:
            if not isinstance(on, str) or not _DATE.fullmatch(on):
                raise TaxonomyError(f"{tok}: verified entries need a YYYY-MM-DD checked_on")
        elif on is not None:
            raise TaxonomyError(f"{tok}: unverified entries must have checked_on null")
        fb = e.get("fallback")
        if fb is not None and (not isinstance(fb, str) or not fb.strip()):
            raise TaxonomyError(f"{tok}: fallback must be a non-empty string when present")
        for k in ("operator", "purpose", "honors_robots_txt", "source_note"):
            if not isinstance(e[k], str) or not e[k].strip():
                raise TaxonomyError(f"{tok}: {k} must be a non-empty string")
        out.append(Crawler(tok, e["operator"], e["category"], e["scope"], e["control_token"],
                           e["purpose"], e["honors_robots_txt"], url, on, e["verified"],
                           e["source_note"], fb))
    return Taxonomy(checked, str(raw.get("note", "")), tuple(out))


def load_taxonomy() -> Taxonomy:
    text = (resources.files("omnirank") / "data" / "ai_crawlers.json").read_text("utf-8")
    try:
        return parse_taxonomy(json.loads(text))
    except json.JSONDecodeError as exc:
        raise TaxonomyError(f"ai_crawlers.json is not valid JSON: {exc.msg}") from exc


_TAXONOMY = load_taxonomy()
CRAWLERS: tuple[Crawler, ...] = _TAXONOMY.crawlers
TABLE_CHECKED_ON: str = _TAXONOMY.checked_on

TRADEOFFS = {
    "training": {
        "label": "Training and dataset crawlers",
        "what": "collect pages to train or improve AI models, or to build datasets used for that",
        "if_allowed": "Your public pages may become part of model training data; you keep no "
                      "say over that crawler's later collection.",
        "if_blocked": "That crawler is asked not to collect your pages from now on. It does "
                      "not remove what was already collected and does not stop other collectors.",
        "caveats": "Some tokens (Google-Extended, Applebot-Extended) are control tokens whose "
                   "exact scope the vendor defines; blocking training says nothing about the "
                   "same vendor's search or user-triggered fetchers.",
    },
    "search": {
        "label": "AI search and retrieval crawlers",
        "what": "index pages so a product can retrieve and cite them in its answers",
        "if_allowed": "Your pages can be retrieved and may be cited or linked in that "
                      "product's answers. OmniRank cannot say how often, or that traffic "
                      "changes.",
        "if_blocked": "Your pages are not added to that product's retrieval index, so they "
                      "cannot be cited from it; any referral traffic from it is also not "
                      "available.",
        "caveats": "A separate token usually governs the same vendor's training and "
                   "user-triggered crawlers: choosing here does not choose there. Classic "
                   "search crawlers (Googlebot, Bingbot) are not part of this choice.",
    },
    "user": {
        "label": "User-triggered fetchers",
        "what": "open one page because a person asked an assistant to read it",
        "if_allowed": "An assistant can read your page when a person points it at the page.",
        "if_blocked": "Assistants that honour robots.txt for user-initiated fetches will not "
                      "read your page on request; several vendors document that these "
                      "fetchers may ignore robots.txt, so a rule may not be honoured.",
        "caveats": "Because a person initiated the request, some vendors treat these "
                   "differently from automatic crawling. Check each vendor's documentation.",
    },
}


def tokens_for(category: str, scope: str = "ai") -> list[Crawler]:
    return [c for c in CRAWLERS if c.category == category and c.scope == scope]


def reference_tokens() -> list[Crawler]:
    return [c for c in CRAWLERS if c.scope == "reference"]


# --- choices ---------------------------------------------------------------------------------------


def validate_choices(choices: dict | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for cat, choice in (choices or {}).items():
        if cat not in CATEGORIES:
            raise PackError(f"unknown crawler category {cat!r}; choose from "
                            f"{', '.join(CATEGORIES)}")
        if choice not in VALID_CHOICES:
            raise PackError(f"choice for {cat!r} must be 'allow' or 'block', got {choice!r}")
        out[cat] = choice
    return out


def policy_from_config(raw: dict | None) -> dict[str, str]:
    """``crawlerPolicy`` (training/search/userFetch) -> {category: choice}."""
    out: dict[str, str] = {}
    for key, choice in (raw or {}).items():
        if key not in CONFIG_KEYS:
            raise PackError(f"unknown crawlerPolicy key {key!r}; choose from "
                            f"{', '.join(CONFIG_KEYS)}")
        out.update(validate_choices({CONFIG_KEYS[key]: choice}))
    return out


# --- robots.txt reading ----------------------------------------------------------------------------


def _truncate(text: str) -> tuple[str, str | None]:
    """Strip a BOM and apply the byte cap. Returns (text, "bytes" if the cap fired)."""
    text = text.removeprefix("﻿")
    raw = text.encode("utf-8", "replace")
    if len(raw) > MAX_ROBOTS_BYTES:
        return raw[:MAX_ROBOTS_BYTES].decode("utf-8", "ignore"), "bytes"
    return text, None


def sanitize_robots(text: str) -> tuple[str, bool]:
    """Strip a BOM and cap the size. Returns (text, truncated)."""
    text, by = _truncate(text)
    return text, by is not None


_DIRECTIVES = ("user-agent", "allow", "disallow", "sitemap", "crawl-delay", "host")


def _unparseable(text: str) -> str | None:
    """A reason when the file is clearly not a robots.txt (e.g. an HTML page served as 200)."""
    if not text.strip():
        return None
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if ":" in line and line.partition(":")[0].strip().lower() in _DIRECTIVES:
            return None
    if "<" in text[:2000]:
        return "the file has no robots.txt directives and looks like an HTML page"
    return None


def _groups(text: str) -> list[tuple[set[str], list[tuple[str, str]]]]:
    """[(user-agents, [(allow|disallow, path)])]. Consecutive User-agent lines share a group;
    other directives (Crawl-delay, Sitemap, ...) neither split nor end it (RFC 9309)."""
    groups: list[tuple[set[str], list[tuple[str, str]]]] = []
    agents: set[str] = set()
    rules: list[tuple[str, str]] = []
    in_agents = False
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        field, _, value = line.partition(":")
        field, value = field.strip().lower(), value.strip()
        if field == "user-agent":
            if not in_agents and (agents or rules):
                groups.append((agents, rules))
                agents, rules = set(), []
            in_agents = True
            agents.add(value.casefold())
        elif field in ("allow", "disallow"):
            in_agents = False
            rules.append((field, value))
    if agents or rules:
        groups.append((agents, rules))
    return groups


def _pattern_matches(pattern: str, path: str) -> bool:
    """RFC 9309 rule match: `pattern` is a prefix of `path`; `*` is any run, a final `$`
    anchors the end. Pure Python, so the answer does not depend on the interpreter."""
    if len(pattern) > MAX_PATTERN:
        return False
    anchored = pattern.endswith("$")
    if anchored:
        pattern = pattern[:-1]
    reach = {0}
    for ch in pattern:
        if ch == "*":
            reach = set(range(min(reach), len(path) + 1))
        else:
            reach = {i + 1 for i in reach if i < len(path) and path[i] == ch}
        if not reach:
            return False
    return len(path) in reach if anchored else True


def _root_blocked(rules: list[tuple[str, str]]) -> bool:
    """Is `/` disallowed? The longest matching rule wins, Allow wins a tie (RFC 9309)."""
    best, blocked = -1, False
    for field, value in rules:
        if value and _pattern_matches(value, "/") and (
                len(value) > best or (len(value) == best and field == "allow")):
            best, blocked = len(value), field == "disallow"
    return blocked


def _star_pairs(robots_text: str | None) -> list[tuple[str, str]]:
    if not robots_text:
        return []
    text, _ = _truncate(robots_text)
    return [(f, v) for agents, rules in _groups(text) if "*" in agents
            for f, v in rules if v]


def star_rules(robots_text: str | None) -> list[str]:
    """The Allow/Disallow lines of the site's own ``User-agent: *`` group(s), verbatim."""
    return [f"{f.capitalize()}: {v}" for f, v in _star_pairs(robots_text)]


def _token_state(groups, c: Crawler, unparseable: str | None = None) -> dict:
    key = c.token.casefold()
    mentioned = any(key in agents for agents, _ in groups)
    applicable = ([r for agents, r in groups if key in agents] if mentioned
                  else [r for agents, r in groups if "*" in agents])
    out = {"token": c.token, "operator": c.operator, "vendor": c.operator,
           "verified": c.verified, "checked_on": c.checked_on, "source": c.source_url,
           "source_url": c.source_url, "marker": c.marker, "note": c.source_note,
           "honors_robots_txt": c.honors_robots_txt, "control_token": c.control_token,
           "mentioned": mentioned, "root_blocked": None, "partial": False}
    if unparseable:
        out["state"] = f"not evaluated ({unparseable})"
        return out
    rules = [x for r in applicable for x in r]
    blocked = _root_blocked(rules)
    partial = (not blocked) and any(f == "disallow" and v for f, v in rules)
    out.update(root_blocked=blocked, partial=partial)
    where = "explicit group" if mentioned else "no explicit group (follows *)"
    if not mentioned and c.fallback:
        where += (f"; vendor says it falls back to {c.fallback} when it has no group: "
                  "evaluated against * instead, not applied")
    out["state"] = (f"{where}; site root {'blocked' if blocked else 'allowed'}"
                    + (" (some paths disallowed)" if partial else ""))
    return out


def _rollup(tokens: list[dict]) -> tuple[str, str]:
    """(state label, effective). The label is the 4-way spec wording; effective ignores mention."""
    if any(t["root_blocked"] is None for t in tokens):
        return STATE_NOT_EVALUATED, STATE_NOT_EVALUATED
    eff = [STATE_BLOCKED if t["root_blocked"] else (STATE_PARTIAL if t["partial"]
                                                    else STATE_ALLOWED) for t in tokens]
    effective = (STATE_BLOCKED if all(e == STATE_BLOCKED for e in eff)
                 else STATE_ALLOWED if all(e == STATE_ALLOWED for e in eff) else STATE_PARTIAL)
    if not any(t["mentioned"] for t in tokens):
        return STATE_NOT_MENTIONED, effective
    return effective, effective


def analyse(robots_text: str | None) -> dict:
    cats = []
    if robots_text is None:
        for cat in CATEGORIES:
            info = TRADEOFFS[cat]
            toks = [_empty_token(c) for c in tokens_for(cat)]
            cats.append({"id": cat, "label": info["label"], "state": STATE_NO_ROBOTS,
                         "effective": STATE_ALLOWED, "mentioned": False, "tokens": toks})
        return {"robots_present": False, "truncated": False, "truncated_by": None,
                "categories": cats, "reference": [_empty_token(c) for c in reference_tokens()]}
    text, by = _truncate(robots_text)
    groups = _groups(text)
    why = _unparseable(text)
    for cat in CATEGORIES:
        toks = [_token_state(groups, c, why) for c in tokens_for(cat)]
        state, effective = _rollup(toks)
        cats.append({"id": cat, "label": TRADEOFFS[cat]["label"], "state": state,
                     "effective": effective, "mentioned": any(t["mentioned"] for t in toks),
                     "tokens": toks})
    reference = [_token_state(groups, c, why) for c in reference_tokens()]
    return {"robots_present": True, "truncated": by is not None, "truncated_by": by,
            "unparseable": why, "categories": cats, "reference": reference}


def _empty_token(c: Crawler) -> dict:
    return {"token": c.token, "operator": c.operator, "vendor": c.operator,
            "verified": c.verified, "checked_on": c.checked_on, "source": c.source_url,
            "source_url": c.source_url, "marker": c.marker, "note": c.source_note,
            "honors_robots_txt": c.honors_robots_txt, "control_token": c.control_token,
            "mentioned": False, "root_blocked": None, "partial": False,
            "state": "no robots.txt in the project (it may be generated at build time)"}


def intent_mismatches(analysis: dict, choices: dict[str, str]) -> list[dict]:
    """Where robots.txt differs from the owner's stated choice, only for configured categories.

    A category whose state could not be evaluated is never a mismatch: no guess."""
    out = []
    for c in analysis["categories"]:
        choice = choices.get(c["id"])
        if choice is None or any(t["root_blocked"] is None for t in c["tokens"]):
            continue
        if choice == "allow":
            bad = [t["token"] for t in c["tokens"] if t["root_blocked"]]
            detail = f"blocked in robots.txt: {', '.join(bad)}"
        else:
            bad = [t["token"] for t in c["tokens"] if not t["root_blocked"]]
            detail = f"not blocked in robots.txt: {', '.join(bad)}"
        if bad:
            out.append({"category": c["id"], "choice": choice, "detail": detail,
                        "state": c["state"]})
    return out


# --- snippet ---------------------------------------------------------------------------------------


def render_snippet(choices: dict | None, robots_text: str | None = None) -> str | None:
    """robots.txt groups for the categories the owner chose, as text. Nothing is written.

    A crawler with its own group ignores the ``*`` group entirely (RFC 9309), so an "allow"
    group that only said ``Allow: /`` would silently lift the site's existing ``*``
    restrictions for that crawler. Allow groups therefore repeat the site's own ``*`` rules,
    EXCEPT a rule that disallows the whole site (it would contradict the owner's "allow"),
    and end with ``Allow: /``: the longest matching rule wins, so the copied rules still
    beat it, and the order also suits parsers that take the first match.
    """
    chosen = validate_choices(choices)
    if not chosen:
        return None
    star = _star_pairs(robots_text)
    dropped = [v for f, v in star if f == "disallow" and _pattern_matches(v, "/")]
    kept = [f"{f.capitalize()}: {v}" for f, v in star
            if not (f == "disallow" and _pattern_matches(v, "/"))]
    text, _ = _truncate(robots_text) if robots_text is not None else ("", None)
    named = {a for agents, _r in _groups(text) for a in agents}
    chosen_tokens = [c for cat in CATEGORIES if cat in chosen for c in tokens_for(cat)]
    existing = [c.token for c in chosen_tokens if c.token.casefold() in named]
    lines = [
        "# Generated by `omnirank` from YOUR per-category choices; printed to stdout only.",
        "# robots.txt is advisory: it asks crawlers, it does not enforce anything. Check what",
        "# really happens in your server logs with `omnirank logs`.",
        "# Per-token verification (UNVERIFIED = not read on the vendor's page; confirm first):",
    ]
    lines += [f"#   {c.token}: {c.marker} ({c.source_url})" for c in chosen_tokens]
    lines += [
        "# RFC 9309: groups that name the same crawler MERGE, so remove any existing group for the",
        "# tokens below before you add this snippet, or its rules combine with the ones below.",
    ]
    if existing:
        lines.append(f"# Existing groups found in your robots.txt for: {', '.join(existing)}"
                     " (remove or edit them first).")
    lines += [
        "# WARNING: a crawler with its own group ignores the `*` (all crawlers) group, so a group",
        "# below would override your existing * restrictions for that crawler. Allow groups",
        "# repeat the * rules found in your robots.txt"
        + ("" if robots_text is not None else " (none was found: check this by hand)") + ".",
    ]
    if dropped:
        lines += [
            f"# Your * group disallows the whole site ({', '.join(sorted(set(dropped)))}). That rule",
            "# is NOT repeated in the allow groups below, because it would contradict your 'allow'",
            "# choice; every other * rule is.",
        ]
    lines += ["# Googlebot, Bingbot and other classic search crawlers are deliberately not touched.",
              ""]
    for cat in CATEGORIES:
        if cat not in chosen:
            continue
        rules = ["Disallow: /"] if chosen[cat] == "block" else [*kept, "Allow: /"]
        lines.append(f"# {cat}: {chosen[cat]} (your choice)")
        lines += [f"User-agent: {c.token}" for c in tokens_for(cat)]
        lines += [*rules, ""]
    return "\n".join(lines)


# --- reporting -------------------------------------------------------------------------------------


def describe(robots_text: str | None, robots_file: str | None) -> dict:
    """Per-category tradeoffs plus what the project's robots.txt does for each token."""
    a = analyse(robots_text)
    cats = []
    for c in a["categories"]:
        info = TRADEOFFS[c["id"]]
        cats.append({"id": c["id"], "label": info["label"], "what": info["what"],
                     "if_allowed": info["if_allowed"], "if_blocked": info["if_blocked"],
                     "caveats": info["caveats"], "owner_decides": True, "state": c["state"],
                     "effective": c["effective"], "tokens": c["tokens"]})
    ai = [c for c in CRAWLERS]
    all_verified = all(c.verified for c in ai)
    unver = [c.token for c in ai if not c.verified]
    return {"disclaimer": DISCLAIMER, "table_verified": all_verified,
            "table_checked_on": TABLE_CHECKED_ON,
            "table_note": (f"dated {TABLE_CHECKED_ON}; {len(ai) - len(unver)} of {len(ai)} "
                           "entries were read on the vendor's page that day"
                           + (f"; UNVERIFIED (not read, confirm at the source): "
                              f"{', '.join(unver)}" if unver else "")),
            "robots_file": robots_file, "truncated": a["truncated"],
            "truncated_by": a.get("truncated_by"), "categories": cats,
            "reference": a["reference"]}


def _tok_line(t: dict) -> str:
    return f"{t['token']} [{t['marker']}]"


def format_text(analysis: dict, choices: dict[str, str]) -> list[str]:
    """Plain-text block for the sweep: state, tradeoff and verification, no recommendation."""
    lines = ["AI crawler policy (informational: never fails a build)", f"  {DISCLAIMER}"]
    if not analysis["robots_present"]:
        lines.append("  No readable robots.txt: nothing is stated for any crawler.")
    if analysis.get("truncated"):
        cap = analysis.get("truncated_by") or "bytes"
        lines.append(f"  robots.txt hit the {cap} cap ({MAX_ROBOTS_BYTES // 1024} KiB, the "
                     "RFC 9309 minimum); only the first part was read.")
    if analysis.get("unparseable"):
        lines.append(f"  Not evaluated: {analysis['unparseable']}.")
    for c in analysis["categories"]:
        info = TRADEOFFS[c["id"]]
        mine = choices.get(c["id"])
        lines.append(f"  {c['id']}: {info['label']}: robots.txt says {c['state']}"
                     + (f"  (your choice: {mine})" if mine else "  (no choice recorded)"))
        lines.append(f"      If allowed: {info['if_allowed']}")
        lines.append(f"      If blocked: {info['if_blocked']}")
        lines.append(f"      Caveats: {info['caveats']}")
        lines.append("      Tokens: " + ", ".join(_tok_line(t) for t in c["tokens"]))
    if analysis["reference"]:
        lines.append("  Reference only (never written into a snippet): "
                     + ", ".join(_tok_line(t) for t in analysis["reference"]))
    return lines


def report_dict(analysis: dict, choices: dict[str, str], mismatches: list[dict]) -> dict:
    d = describe(None, None)
    return {"checkedOn": TABLE_CHECKED_ON, "tableVerified": d["table_verified"],
            "tableNote": d["table_note"], "disclaimer": DISCLAIMER,
            "robotsTxtPresent": analysis["robots_present"], "truncated": analysis["truncated"],
            "truncatedBy": analysis.get("truncated_by"),
            "notEvaluatedReason": analysis.get("unparseable"),
            "configured": choices, "mismatches": mismatches,
            "categories": [{
                "id": c["id"], "state": c["state"], "effective": c["effective"],
                "ifAllowed": TRADEOFFS[c["id"]]["if_allowed"],
                "ifBlocked": TRADEOFFS[c["id"]]["if_blocked"],
                "tokens": [{"token": t["token"], "operator": t["operator"],
                            "verified": t["verified"], "checkedOn": t["checked_on"],
                            "source": t["source_url"], "honorsRobotsTxt": t["honors_robots_txt"],
                            "state": t["state"]} for t in c["tokens"]]}
                for c in analysis["categories"]],
            "reference": [{"token": t["token"], "operator": t["operator"],
                           "verified": t["verified"], "checkedOn": t["checked_on"],
                           "source": t["source_url"], "state": t["state"]}
                          for t in analysis["reference"]]}
