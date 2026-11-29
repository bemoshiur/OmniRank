"""robots.txt as a crawl gate for the ``OmniRank`` user-agent (RFC 9309).

The file is parsed ONCE into a compiled rule index and verdicts are cached per path.
Matching is RFC 9309 section 2.2.2: the most specific (longest) matching rule wins, an
``Allow`` wins a tie, ``*`` matches any run of characters and a trailing ``$`` anchors
the end. Literal rules (most of any real file) are looked up through the prefixes of the
path (O(path length) set lookups); wildcard rules are indexed by their literal prefix and
only the candidates whose prefix matches are run through a linear-time glob matcher (no
regex, so no backtracking blow-up).

Why not ``urllib.robotparser`` (as ``omnirank.robots`` uses for findings)? On Python
3.11-3.13 it has no wildcards and is first-match, and it re-scans every rule for every
URL (a 20,000-rule file made a 200-URL check take seconds). This matcher implements the
RFC directly; tests/test_crawl_fixes.py checks it against the RFC examples.

Fetch outcomes, RFC 9309 section 2.3.1: 2xx -> rules; 4xx ("unavailable") -> allow
everything; 5xx or unreachable -> disallow everything. Redirects are followed by the
crawler (up to 5 hops, see crawler.py); more than 5, or a loop, counts as unavailable.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from urllib.parse import urlsplit

from .urls import _pct

AGENT = "OmniRank"
MAX_ROBOTS_BYTES = 512 * 1024
MAX_CRAWL_DELAY = 30.0
MAX_CACHE = 100_000


def _glob_match(pattern: str, text: str) -> bool:
    """Full match of ``pattern`` (``*`` = any run) against ``text``; O(len(p) * len(t))
    worst case, no regex and no backtracking blow-up."""
    p = t = 0
    star = -1
    mark = 0
    while t < len(text):
        if p < len(pattern) and pattern[p] != "*" and pattern[p] == text[t]:
            p += 1
            t += 1
        elif p < len(pattern) and pattern[p] == "*":
            star, mark = p, t
            p += 1
        elif star != -1:
            p = star + 1
            mark += 1
            t = mark
        else:
            return False
    while p < len(pattern) and pattern[p] == "*":
        p += 1
    return p == len(pattern)


def rule_matches(rule: str, path: str) -> bool:
    """robots.txt path rule semantics: prefix match, ``*`` wildcard, trailing ``$`` anchor."""
    if rule.endswith("$"):
        return _glob_match(rule[:-1], path)
    return _glob_match(rule + "*", path)


def _groups(text: str) -> list[tuple[list[str], list[tuple[str, str]], float | None]]:
    """(agents, [(field, path)], crawl_delay) per group; consecutive User-agent lines share."""
    groups: list[tuple[list[str], list[tuple[str, str]], float | None]] = []
    agents: list[str] = []
    rules: list[tuple[str, str]] = []
    delay: float | None = None
    in_agents = False
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        name, _, value = line.partition(":")
        name, value = name.strip().lower(), value.strip()
        if name == "user-agent":
            if not in_agents and agents:
                groups.append((agents, rules, delay))
                agents, rules, delay = [], [], None
            agents.append(value.lower())
            in_agents = True
            continue
        in_agents = False
        if name in ("allow", "disallow"):
            rules.append((name, value))
        elif name == "crawl-delay":
            try:
                delay = float(value)
            except ValueError:
                pass
    if agents:
        groups.append((agents, rules, delay))
    return groups


class RuleIndex:
    """Compiled Allow/Disallow rules of the applicable group(s)."""

    def __init__(self, rules: list[tuple[str, str]]):
        self.prefix: dict[str, bool] = {}        # literal rule -> allow?
        self.exact: dict[str, bool] = {}         # literal rule ending in $ -> allow?
        self.wild: dict[str, list[tuple[str, bool]]] = {}
        self.count = 0
        for kind, value in rules:
            if not value:
                continue                          # "Disallow:" with no path = no rule
            path = _pct(value)
            if not path.startswith(("/", "*")):
                path = "/" + path
            allow = kind == "allow"
            self.count += 1
            body = path.removesuffix("$")
            if "*" not in body:
                table = self.exact if path.endswith("$") else self.prefix
                table[body] = table.get(body, False) or allow
            else:
                lead = body.split("*", 1)[0]
                self.wild.setdefault(lead, []).append((path, allow))

    def allowed(self, path: str) -> bool:
        best_len, best_allow = -1, True
        for end in range(len(path) + 1):
            stem = path[:end]
            allow = self.prefix.get(stem)
            if allow is not None and (len(stem) > best_len or (len(stem) == best_len
                                                               and allow)):
                best_len, best_allow = len(stem), allow
            for rule, allow in self.wild.get(stem, ()):
                if rule_matches(rule, path):
                    n = len(rule)
                    if n > best_len or (n == best_len and allow):
                        best_len, best_allow = n, allow
        allow = self.exact.get(path)
        if allow is not None and (len(path) + 1 > best_len or
                                  (len(path) + 1 == best_len and allow)):
            best_len, best_allow = len(path) + 1, allow
        return best_allow


@dataclass
class RobotsGate:
    status: int
    policy: str                       # "rules" | "allow-all" | "disallow-all"
    text: str = ""
    mode: str | None = None           # "rfc9309" for "rules"
    reason: str | None = None
    crawl_delay: float | None = None
    sitemaps: list[str] = field(default_factory=list)
    redirects: list[str] = field(default_factory=list)
    _index: RuleIndex | None = field(default=None, repr=False)
    _cache: dict[str, bool] = field(default_factory=dict, repr=False)

    @classmethod
    def from_response(cls, status: int, text: str) -> RobotsGate:
        if 200 <= status < 300:
            return cls._from_text(status, text[:MAX_ROBOTS_BYTES])
        if 400 <= status < 500:
            return cls(status=status, policy="allow-all", reason="unavailable")
        return cls(status=status, policy="disallow-all", reason="unreachable")

    @classmethod
    def _from_text(cls, status: int, text: str) -> RobotsGate:
        gate = cls(status=status, policy="rules", text=text, mode="rfc9309")
        groups = _groups(text)
        mine = [g for g in groups if "omnirank" in g[0]]
        chosen = mine or [g for g in groups if "*" in g[0]]
        gate._index = RuleIndex([r for g in chosen for r in g[1]])
        delays = [g[2] for g in chosen if g[2] is not None]
        if delays:
            gate.crawl_delay = min(max(delays), MAX_CRAWL_DELAY)
        for raw in text.splitlines():
            name, _, value = raw.split("#", 1)[0].partition(":")
            if name.strip().lower() == "sitemap" and value.strip():
                gate.sitemaps.append(value.strip())
        return gate

    def allowed(self, url: str) -> bool:
        if self.policy == "allow-all":
            return True
        if self.policy == "disallow-all":
            return False
        parts = urlsplit(url)
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        if path == "/robots.txt":
            return True
        cached = self._cache.get(path)
        if cached is None:
            cached = self._index.allowed(path)
            if len(self._cache) < MAX_CACHE:
                self._cache[path] = cached
        return cached

    def to_dict(self) -> dict:
        return {"status": self.status, "policy": self.policy, "mode": self.mode,
                "reason": self.reason, "crawl_delay": self.crawl_delay,
                "sitemaps": list(self.sitemaps), "redirects": list(self.redirects),
                "rules": self._index.count if self._index else 0, "agent": AGENT}
