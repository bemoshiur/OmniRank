"""robots.txt as a crawl gate for the ``OmniRank`` user-agent (RFC 9309).

Exact evaluation reuses ``omnirank.robots.disallowed_urls`` (the stdlib matcher, guarded
by behaviour probes). When that refuses -- the rules need wildcards or longest-match and
this interpreter's matcher cannot do them -- the crawl does NOT guess in the permissive
direction: every ``Disallow`` of the applicable group wins over every ``Allow``
("conservative" mode). Over-blocking only costs coverage; under-blocking would fetch pages
the site asked us not to.

Fetch outcomes, per RFC 9309 section 2.3.1: 2xx -> rules; 4xx -> allow everything;
5xx or unreachable -> disallow everything.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from urllib.parse import urlsplit

from .. import robots

AGENT = "OmniRank"
MAX_ROBOTS_BYTES = 512 * 1024
MAX_CRAWL_DELAY = 30.0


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


@dataclass
class RobotsGate:
    status: int
    policy: str                       # "rules" | "allow-all" | "disallow-all"
    text: str = ""
    mode: str | None = None           # "exact" | "conservative" (only for "rules")
    reason: str | None = None
    crawl_delay: float | None = None
    sitemaps: list[str] = field(default_factory=list)
    _disallows: list[str] = field(default_factory=list, repr=False)

    @classmethod
    def from_response(cls, status: int, text: str) -> RobotsGate:
        if 200 <= status < 300:
            return cls._from_text(status, text[:MAX_ROBOTS_BYTES])
        if 400 <= status < 500:
            return cls(status=status, policy="allow-all")
        return cls(status=status, policy="disallow-all")

    @classmethod
    def _from_text(cls, status: int, text: str) -> RobotsGate:
        gate = cls(status=status, policy="rules", text=text)
        groups = _groups(text)
        mine = [g for g in groups if "omnirank" in g[0]]
        chosen = mine or [g for g in groups if "*" in g[0]]
        gate._disallows = [v for g in chosen for f, v in g[1] if f == "disallow" and v]
        delays = [g[2] for g in chosen if g[2] is not None]
        if delays:
            gate.crawl_delay = min(max(delays), MAX_CRAWL_DELAY)
        for raw in text.splitlines():
            name, _, value = raw.split("#", 1)[0].partition(":")
            if name.strip().lower() == "sitemap" and value.strip():
                gate.sitemaps.append(value.strip())
        verdict = robots.disallowed_urls(text, ["https://probe.invalid/"], agent=AGENT)
        gate.mode = "exact" if verdict.evaluated else "conservative"
        gate.reason = verdict.reason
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
        if self.mode == "exact":
            verdict = robots.disallowed_urls(self.text, [url], agent=AGENT)
            if verdict.evaluated:
                return not verdict.disallowed
        return not any(rule_matches(rule, path) for rule in self._disallows)

    def to_dict(self) -> dict:
        return {"status": self.status, "policy": self.policy, "mode": self.mode,
                "reason": self.reason, "crawl_delay": self.crawl_delay,
                "sitemaps": list(self.sitemaps), "agent": AGENT}
