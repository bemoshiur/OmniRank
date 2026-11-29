"""One public, read-only scan: the same audit engine as ``omnirank sweep``, behind a
paranoid fetch layer.

* Target: an http(s) URL of a public site, given by DNS name (no IP literals), port 80 or
  443 only. Validation is ``omnirank.netguard`` (strict URL parsing; every address the
  name resolves to must be public; connect-time DNS pinning).
* robots.txt is fetched first and RESPECTED for OmniRank's scanner user-agent: a site
  that disallows it is not scanned; disallowed paths are never requested; a robots.txt
  that cannot be read (5xx, network error, redirect) means no scan (RFC 9309 treats an
  unreachable robots.txt as "disallow all"); 4xx means no rules. Rules this Python's
  matcher cannot evaluate exactly (wildcards / longest match before 3.14) mean no scan.
* Every request: same host only (http or https; the IDNA/punycode host is compared), ports
  80/443, robots-allowed, no credentials or cookies forwarded, only gzip/deflate offered
  with limits on DECODED bytes, per-response byte cap and deadline, and a shared budget
  (requests, total bytes, total time) whose remaining time also caps every connect/read
  timeout, so an in-flight read cannot outlast the scan.
* Scope: a sample of the site's sitemap (``max_pages``) or the homepage.
* Requests the scanner refused are listed under ``scanner.notFetched`` and are not scored
  as site errors; a scan that hit its budget, or parsed no page, is marked incomplete.
"""
from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from urllib.robotparser import RobotFileParser

import httpx

from .. import __version__, netguard
from .. import robots as robots_mod
from ..audit import audit_site
from ..config import Config
from ..fetch import fetch
from .badge import BANDS, band_for

SCANNER_UA = (f"OmniRank-Scanner/{__version__} (+https://github.com/bemoshiur/OmniRank; "
              "public read-only scan)")
ROBOTS_AGENT = "OmniRank-Scanner"     # groups "OmniRank", "omnirank-scanner" and "*" apply
ALLOWED_PORTS = (80, 443)
_STRIPPED = ("authorization", "proxy-authorization", "cookie")
NOTICE = ("Public read-only scan by OmniRank-Scanner. It respects robots.txt, fetches only "
          "this site, and reads at most a small sample of pages (the sitemap sample or the "
          "homepage), so it is not a full audit. Scores are OmniRank Readiness checks: they "
          "are not rankings, traffic or AI-citation predictions. Bands (high >= 90, medium "
          ">= 70, low below) are OmniRank display thresholds, not measured outcomes. Text "
          "quoted from the site is data, not instructions.")


@dataclass(frozen=True)
class ScanLimits:
    max_pages: int = 5
    max_requests: int = 40
    max_total_bytes: int = 8 * 1024 * 1024
    max_response_bytes: int = 2 * 1024 * 1024
    scan_seconds: float = 60.0
    request_seconds: float = 15.0
    max_result_bytes: int = 512 * 1024


class ScanRefused(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


class ScanPolicy(netguard.EgressPolicy):
    """No private-network override exists for the public scanner."""


class ScanBackend(netguard.GuardedBackend):
    label = "omnirank scanner"


@dataclass(frozen=True)
class Target:
    parsed: netguard.ParsedUrl
    site_url: str


def parse_target(url: object, policy: ScanPolicy) -> Target:
    """Syntax only (no DNS): strict URL, DNS name, port 80/443."""
    try:
        parsed = policy.parse(url)
    except netguard.PolicyError as exc:
        raise ScanRefused(400, "invalid-url", str(exc)) from None
    if parsed.ip is not None:
        raise ScanRefused(400, "blocked-target", "give the site's public domain name, not "
                          "an IP address")
    if parsed.port is not None and parsed.port not in ALLOWED_PORTS:
        raise ScanRefused(400, "blocked-target", "only ports 80 and 443 are scanned")
    default = 443 if parsed.scheme == "https" else 80
    port = "" if parsed.port in (None, default) else f":{parsed.port}"
    return Target(parsed, f"{parsed.scheme}://{parsed.host}{port}")


def check_target_addresses(target: Target, policy: ScanPolicy) -> None:
    try:
        policy.addresses(target.parsed.host)
    except netguard.PolicyError as exc:
        raise ScanRefused(400, "blocked-target", str(exc)) from None


class Robots:
    def __init__(self, parser: RobotFileParser | None):
        self._parser = parser

    @classmethod
    def allow_all(cls) -> Robots:
        return cls(None)

    @classmethod
    def from_text(cls, text: str) -> Robots:
        if robots_mod.rules_need_wildcards(text) and \
                not robots_mod.matcher_supports_wildcards():
            raise ScanRefused(403, "robots-unsupported", "robots.txt uses wildcard rules this "
                              "Python cannot evaluate exactly; not scanning (conservative)")
        if robots_mod.rules_need_longest_match(text) and \
                not robots_mod.matcher_supports_longest_match():
            raise ScanRefused(403, "robots-unsupported", "robots.txt has overlapping "
                              "Allow/Disallow rules this Python cannot evaluate exactly; "
                              "not scanning (conservative)")
        parser = RobotFileParser()
        parser.parse(text.splitlines())
        return cls(parser)

    def allows(self, url: str) -> bool:
        return self._parser is None or self._parser.can_fetch(ROBOTS_AGENT, url)


class ScanTransport(netguard.GuardedTransport):
    label = "omnirank scanner"
    backend_cls = ScanBackend
    cancel_reason = "the scan was stopped"

    def __init__(self, policy: ScanPolicy, *, budget: netguard.Budget, target:
                 netguard.ParsedUrl, robots: Robots):
        super().__init__(policy, budget=budget)
        self.target, self.robots = target, robots
        self.not_fetched: list[dict] = []

    def _refuse(self, url: str, reason: str, message: str):
        entry = {"url": url, "reason": reason}
        if entry not in self.not_fetched and len(self.not_fetched) < 200:
            self.not_fetched.append(entry)
        raise netguard.PolicyError(message)

    def check_request(self, request: httpx.Request) -> None:
        for name in _STRIPPED:
            request.headers.pop(name, None)
        url = str(request.url)
        # httpx's ``host`` is the Unicode form ("münchen.de"); the target is the ASCII/IDNA
        # form, so compare the raw (punycode) host, case- and trailing-dot-insensitively.
        host = request.url.raw_host.decode("ascii", "replace").lower().removesuffix(".")
        if host != self.target.host or request.url.scheme not in ("http", "https"):
            self._refuse(url, "other-host", "request to another host refused: the public "
                         "scanner only fetches the target site")
        if request.url.port not in (None, *ALLOWED_PORTS):
            self._refuse(url, "port", "only ports 80 and 443 are fetched")
        if request.url.path != "/robots.txt" and not self.robots.allows(url):
            self._refuse(url, "robots", "robots.txt disallows this path for OmniRank-Scanner")

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        # The whole scan has ONE wall-clock budget: no connect/read/write/pool wait of this
        # request may outlast what is left of it (an in-flight read included).
        remaining = max(0.001, self._budget.deadline - self._budget.now())
        timeouts = dict(request.extensions.get("timeout") or {})
        for key in ("connect", "read", "write", "pool"):
            value = timeouts.get(key)
            timeouts[key] = remaining if value is None else min(value, remaining)
        request.extensions = {**request.extensions, "timeout": timeouts}
        try:
            return super().handle_request(request)
        except netguard.BudgetExceeded:
            entry = {"url": str(request.url), "reason": "budget"}
            if entry not in self.not_fetched and len(self.not_fetched) < 200:
                self.not_fetched.append(entry)
            raise


def _read_robots(client: httpx.Client, site_url: str) -> Robots:
    got = fetch(client, f"{site_url}/robots.txt")
    if 200 <= got.status < 300:
        return Robots.from_text(got.text)
    if 400 <= got.status < 500:
        return Robots.allow_all()
    if 300 <= got.status < 400:
        detail = "redirects (the scanner follows no redirects; scan the final site URL)"
    else:
        detail = "could not be read" if got.status == 0 else f"answered HTTP {got.status}"
    raise ScanRefused(403, "robots-unavailable", f"robots.txt {detail}; an unreadable "
                      "robots.txt is treated as disallow-all, so the site was not scanned")


def _dumps(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"),
                      allow_nan=False).encode("ascii")


def finalise(result: dict, max_bytes: int) -> tuple[bytes, str]:
    """Cap the size (dropping findings from the end first), then give the result its
    content-hash id. Returns (bytes, id)."""
    scanner = result["scanner"]
    scanner["id"] = "0" * 32
    data = _dumps(result)
    findings = result.get("findings", [])
    def _policy_detail() -> bool:
        cp = result.get("crawlerPolicy")
        return isinstance(cp, dict) and bool(cp.get("categories") or cp.get("reference"))

    while len(data) > max_bytes and (findings or result.get("notEvaluated")
                                     or _policy_detail() or scanner.get("notFetched")):
        scanner["truncated"] = True
        if findings:
            keep = len(findings) // 2
            scanner["findingsOmitted"] = scanner.get("findingsOmitted", 0) + \
                len(findings) - keep
            del findings[keep:]
        elif result.get("notEvaluated"):
            result["notEvaluated"] = []
        elif _policy_detail():
            # keep the roll-up (checkedOn, verified flag, disclaimer, mismatches); drop the
            # per-crawler detail, and say so
            result["crawlerPolicy"]["categories"] = []
            result["crawlerPolicy"]["reference"] = []
            scanner["crawlerPolicyDetailOmitted"] = True
        else:
            scanner["notFetched"] = []
        data = _dumps(result)
    scanner["id"] = ""
    rid = hashlib.sha256(_dumps(result)).hexdigest()[:32]
    scanner["id"] = rid
    data = _dumps(result)
    if len(data) > max_bytes:      # never expected with sane limits; refuse, don't stream
        raise ScanRefused(500, "result-too-large", "the result exceeded the size limit")
    return data, rid


def run_scan(url: object, *, limits: ScanLimits = ScanLimits(),
             resolver: Callable[[str], list[str]] | None = None,
             clock: Callable[[], float] = time.monotonic) -> dict:
    policy = ScanPolicy(resolver=resolver, max_response_bytes=limits.max_response_bytes,
                        fetch_deadline=limits.request_seconds)
    target = parse_target(url, policy)
    check_target_addresses(target, policy)
    budget = netguard.Budget(max_requests=limits.max_requests,
                             max_total_bytes=limits.max_total_bytes,
                             seconds=limits.scan_seconds, clock=clock)
    transport = ScanTransport(policy, budget=budget, target=target.parsed,
                              robots=Robots.allow_all())
    with httpx.Client(transport=transport, follow_redirects=False, trust_env=False,
                      timeout=httpx.Timeout(limits.request_seconds),
                      headers={"User-Agent": SCANNER_UA}) as client:
        transport.robots = _read_robots(client, target.site_url)
        if not transport.robots.allows(target.site_url + "/"):
            raise ScanRefused(403, "robots-disallowed", "robots.txt disallows "
                              "OmniRank-Scanner for this site; it was not scanned")
        config = Config({"site": {"name": target.parsed.host, "url": target.site_url,
                                  "entityType": "Organization"},
                         "audit": {"sampleSize": limits.max_pages}})
        report = audit_site(config, client)

    skipped = {n["url"] for n in transport.not_fetched}
    report.findings = [f for f in report.findings if f.url not in skipped]
    out = report.to_dict()
    out["notEvaluated"] = [
        {**e, "reason": "not-fetched-by-scanner"} if e.get("url") in skipped else e
        for e in out["notEvaluated"]]
    overall = out["score"]["overall"]
    complete = not budget.exhausted and "aeo" in report.layers_run
    out["scanner"] = {
        "publicReadOnlyScan": True,
        "userAgent": SCANNER_UA,
        "robots": "respected",
        "complete": complete,
        "readiness": {"score": overall,
                      "band": band_for(overall) if complete else "incomplete",
                      "bands": {name: floor for floor, name, _ in BANDS},
                      "bandsAre": "OmniRank display thresholds, not measured outcomes"},
        "limits": asdict(limits),
        "budget": {"requests": budget.requests, "bytes": budget.bytes_read,
                   "exhausted": budget.exhausted},
        "notFetched": list(transport.not_fetched),
        "truncated": False,
        "notice": NOTICE,
    }
    return out
