"""The crawl loop: robots.txt, sitemaps, breadth-first link discovery, redirect chains.

Deterministic by construction: URLs are fetched level by level, a level's GETs may run in
parallel (``concurrency``) but results are consumed in discovery order, and redirect hops
are followed sequentially. Every request goes through ``Fetcher.get`` (egress policy, rate
limit, byte cap); every URL (including each redirect hop) is checked against robots.txt
and the same-site rule before it is requested.
"""
from __future__ import annotations

import hashlib
import threading
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field

import httpx

from ..mcp_server import EgressPolicy, PolicyError
from .custom import Extractor, ExtractRunner
from .fetcher import Fetcher, RateLimiter, Response
from .parse import parse_page
from .render import Renderer, SubrequestGuard
from .robotsgate import MAX_ROBOTS_BYTES, RobotsGate
from .sitemap import SitemapResult, collect
from .text import clean
from .urls import host_of, normalize, origin, same_site

HTML_TYPES = ("text/html", "application/xhtml+xml")
MAX_EXTRACT_TIMEOUTS = 3
EXTERNAL_MAX_BYTES = 65536
MAX_EXTERNAL_TOTAL = 200
MAX_LINKS_TOTAL = 200_000          # links kept for the report (discovery is not cut)
MAX_ROBOTS_REDIRECTS = 5           # RFC 9309 2.3.1.2


class CrawlAborted(Exception):
    """An unexpected error stopped the crawl; ``result`` holds what was gathered."""

    def __init__(self, result, error: BaseException):
        super().__init__(str(error))
        self.result, self.error = result, error


class CrawlError(Exception):
    pass


def _bounded(name: str, value, low, high):
    if not low <= value <= high:
        raise ValueError(f"{name} must be between {low} and {high}")


@dataclass
class CrawlConfig:
    start_url: str
    max_urls: int = 500
    max_depth: int = 10
    delay: float = 1.0
    concurrency: int = 2
    max_redirects: int = 5
    max_page_bytes: int = 5_000_000
    max_total_bytes: int = 500_000_000
    max_seconds: float = 1800.0
    timeout: float = 15.0
    check_external: bool = False
    external_per_host: int = 5

    def __post_init__(self):
        _bounded("max_urls", self.max_urls, 1, 100_000)
        _bounded("max_depth", self.max_depth, 0, 100)
        _bounded("delay", self.delay, 0, 60)
        _bounded("concurrency", self.concurrency, 1, 8)
        _bounded("max_redirects", self.max_redirects, 0, 20)
        _bounded("max_page_bytes", self.max_page_bytes, 100, 50_000_000)
        _bounded("max_total_bytes", self.max_total_bytes, 100, 10_000_000_000)
        _bounded("max_seconds", self.max_seconds, 0.001, 86_400)
        _bounded("timeout", self.timeout, 0.1, 300)
        _bounded("external_per_host", self.external_per_host, 1, 100)


@dataclass
class CrawlResult:
    start_url: str
    site_host: str
    config: dict
    robots: dict
    sitemap: SitemapResult
    records: dict[str, dict] = field(default_factory=dict)
    links: list[dict] = field(default_factory=list)
    redirect_edges: list[tuple[str, str]] = field(default_factory=list)
    tokens: dict[str, list[str]] = field(default_factory=dict)
    blocked_by_robots: list[str] = field(default_factory=list)
    probe: dict | None = None
    external: list[dict] = field(default_factory=list)
    exhausted: str | None = None
    bytes_downloaded: int = 0
    rendered: bool = False
    links_truncated: bool = False
    content_hashes: dict[str, str] = field(default_factory=dict)
    aborted: str | None = None


def crawl(cfg: CrawlConfig, *, transport: httpx.BaseTransport, policy: EgressPolicy,
          renderer: Renderer | None = None, extractors: Iterable[Extractor] = (),
          sleep: Callable[[float], None] = time.sleep,
          now: Callable[[], float] = time.monotonic,
          extract_budget: float = 2.0) -> CrawlResult:
    start = normalize(cfg.start_url)
    if start is None:
        raise CrawlError("the start URL must be an absolute http(s) URL without user info")
    try:
        policy.check_url(start)
    except PolicyError as exc:
        raise CrawlError(str(exc)) from None
    run = _Crawl(cfg, start, transport, policy, renderer, list(extractors), sleep, now,
                 extract_budget)
    try:
        return run.run()
    except Exception as exc:  # keep what was crawled; re-raised as CrawlAborted
        if run.result is None:
            raise
        run.result.aborted = clean(f"{type(exc).__name__}: {exc}", 300)
        raise CrawlAborted(run.result, exc) from exc
    finally:
        run.close()


class _Crawl:
    def __init__(self, cfg, start, transport, policy, renderer, extractors, sleep, now,
                 extract_budget):
        self.cfg, self.start, self.renderer, self.extractors = cfg, start, renderer, extractors
        self.now = now
        self.deadline = now() + cfg.max_seconds
        self.limiter = RateLimiter(cfg.delay, sleep=sleep, now=now)
        self.fetcher = Fetcher(transport, policy, limiter=self.limiter,
                               max_bytes=cfg.max_page_bytes, timeout=cfg.timeout)
        self.site_host = host_of(start)
        self.extract_runner = ExtractRunner(extract_budget) if extractors else None
        self.extract_timeouts: dict[str, int] = {}
        self.locations: dict[str, str] = {}      # raw Location header per 3xx URL
        self.result: CrawlResult | None = None
        self.gate: RobotsGate | None = None
        self.queued: set[str] = set()
        self.lock = threading.Lock()

    def close(self) -> None:
        self.fetcher.close()
        if self.extract_runner is not None:
            self.extract_runner.close()

    # --- requests -------------------------------------------------------------------

    def _get(self, url: str, max_bytes: int | None = None) -> Response | None:
        """One request, or None once a budget is exhausted (nothing is sent then)."""
        res = self.result
        if res.exhausted in ("time", "bytes"):      # max-urls only stops new pages
            return None
        if self.now() > self.deadline:
            with self.lock:
                res.exhausted = res.exhausted or "time"
            return None
        resp = self.fetcher.get(url, max_bytes)
        with self.lock:                    # _get runs in worker threads
            res.bytes_downloaded += len(resp.body)
            if res.bytes_downloaded > self.cfg.max_total_bytes:
                res.exhausted = "bytes"
        return resp

    # --- main ---------------------------------------------------------------------------

    def run(self) -> CrawlResult:
        cfg, start = self.cfg, self.start
        site = origin(start)
        self.result = res = CrawlResult(
            start_url=start, site_host=self.site_host,
            config={k: v for k, v in asdict(cfg).items() if k != "start_url"},
            robots={}, sitemap=SitemapResult(), rendered=self.renderer is not None)
        self.gate = self._robots(f"{site}/robots.txt")
        res.robots = self.gate.to_dict()
        if self.renderer is not None and hasattr(self.renderer, "bind"):
            self.renderer.bind(SubrequestGuard(self._subfetch, self.site_host))
        if self.gate.crawl_delay and self.gate.crawl_delay > self.limiter.interval:
            self.limiter.interval = self.gate.crawl_delay

        res.sitemap = collect(self._get_or_empty, self.gate.sitemaps, f"{site}/sitemap.xml",
                              self.site_host, self.gate.allowed)

        self._bfs([(start, 0)], source="start")
        seeds = [u for u in res.sitemap.urls if u not in self.queued]
        self._bfs([(u, 0) for u in seeds], source="sitemap")

        probe = f"{site}/omnirank-404-probe-{hashlib.sha256(start.encode()).hexdigest()[:12]}"
        if self.gate.allowed(probe):
            resp = self._get(probe)
            if resp is not None:
                res.probe = {"url": probe, "status": resp.status}
        if cfg.check_external:
            self._check_external()
        return res

    def _robots(self, url: str) -> RobotsGate:
        """Fetch robots.txt, following up to 5 redirects (RFC 9309 2.3.1.2). Every hop goes
        through the egress policy; hops may leave the host (the RFC allows it) and the
        rules still apply to the crawled site. A loop or more than 5 hops = "unavailable"
        (allow all, 2.3.1.3); a refused or failed hop = "unreachable" (disallow all)."""
        seen = [url]
        hops: list[str] = []
        current = url
        while True:
            resp = self._get(current, MAX_ROBOTS_BYTES)
            if resp is None or resp.status == 0:
                gate = RobotsGate.from_response(0, "")
                gate.reason = "unreachable" if resp is None or not resp.blocked \
                    else "redirect-refused-by-egress-policy"
                break
            if not 300 <= resp.status < 400:
                gate = RobotsGate.from_response(resp.status, resp.text())
                break
            nxt = normalize(resp.headers.get("location", ""), current)
            if nxt is None or nxt in seen or len(hops) >= MAX_ROBOTS_REDIRECTS:
                gate = RobotsGate.from_response(404, "")
                gate.reason = ("invalid-redirect" if nxt is None else
                               "redirect-loop" if nxt in seen else "too-many-redirects")
                break
            hops.append(nxt)
            seen.append(nxt)
            current = nxt
        gate.redirects = hops
        return gate

    def _subfetch(self, url: str) -> Response | None:
        """A browser sub-request, fetched by the crawl itself (egress policy incl. the
        connect-time check, rate limit, byte cap, robots.txt); never follows redirects."""
        target = normalize(url)
        if target is None or not same_site(target, self.site_host) or \
                not self.gate.allowed(target):
            return None
        resp = self._get(target)
        if resp is None or resp.status == 0:
            return None
        return resp

    def _get_or_empty(self, url: str, max_bytes: int) -> Response:
        resp = self._get(url, max_bytes)
        return resp if resp is not None else Response(url, 0, {}, b"", False, 0,
                                                      error="crawl budget exhausted")

    def _bfs(self, frontier: list[tuple[str, int]], *, source: str) -> None:
        res, cfg = self.result, self.cfg
        pool = ThreadPoolExecutor(max_workers=cfg.concurrency) if cfg.concurrency > 1 else None
        try:
            for url, _ in frontier:
                if url not in self.queued:
                    self.queued.add(url)
            level_source = source
            while frontier and not res.exhausted:
                batch: list[tuple[str, int]] = []
                full = False
                for url, depth in frontier:
                    if url in res.records:
                        continue
                    if not self.gate.allowed(url):
                        if url not in res.blocked_by_robots:
                            res.blocked_by_robots.append(url)
                        continue
                    if len(res.records) + len(batch) >= cfg.max_urls:
                        full = True               # set after this batch is fetched
                        break
                    batch.append((url, depth))
                urls = [u for u, _ in batch]
                responses = list(pool.map(self._get, urls)) if pool else \
                    [self._get(u) for u in urls]
                nxt: list[tuple[str, int]] = []
                for (url, depth), resp in zip(batch, responses, strict=True):
                    if resp is None or url in res.records:
                        continue
                    targets = self._process(url, resp, depth, level_source)
                    if 300 <= resp.status < 400:
                        targets += self._follow(url, resp, depth)
                    if depth + 1 > cfg.max_depth:
                        continue
                    for target in targets:
                        if target not in self.queued:
                            self.queued.add(target)
                            nxt.append((target, depth + 1))
                frontier = nxt
                level_source = "link"
                if full:
                    res.exhausted = res.exhausted or "max-urls"
        finally:
            if pool is not None:
                pool.shutdown(wait=True)

    # --- one page -----------------------------------------------------------------------

    def _process(self, url: str, resp: Response, depth: int, source: str) -> list[str]:
        """Record ``resp`` under ``url``; return the followable internal links found."""
        res = self.result
        rec: dict = {
            "url": url, "source": source, "crawl_depth": depth, "status": resp.status,
            "error": resp.error, "blocked_by_policy": resp.blocked,
            "content_type": resp.content_type or None, "bytes": len(resp.body),
            "truncated": resp.truncated, "elapsed_ms": resp.elapsed_ms,
            "x_robots_tag": clean(resp.headers["x-robots-tag"], 200).lower()
            if "x-robots-tag" in resp.headers else None,
            "location": clean(resp.headers["location"], 2048)
            if 300 <= resp.status < 400 and "location" in resp.headers else None,
            "skipped": resp.skipped,
            "parsed": False, "title": None, "h1": [], "description": None,
            "canonical": None, "meta_robots": None, "hreflang": [], "word_count": None,
            "images_missing_alt": [], "images_missing_dimensions": [], "redirect": None,
        }
        res.records[url] = rec
        if 300 <= resp.status < 400 and "location" in resp.headers:
            self.locations[url] = resp.headers["location"]
        if not (200 <= resp.status < 300 and resp.content_type in HTML_TYPES
                and not resp.truncated and resp.body):
            return []
        html = resp.text()
        rendered_html = html
        if self.renderer is not None:
            try:
                rendered_html = self.renderer.render(url, html)
                rec["rendered"] = True
                rec["raw_word_count"] = len(parse_page(url, html).tokens)
            except Exception as exc:  # noqa: BLE001 - a browser failure must not stop the crawl
                rec["rendered"] = False
                rec["render_error"] = clean(exc, 200)
        info = parse_page(url, rendered_html)
        rec.update(parsed=True, title=info.title, h1=info.h1, description=info.description,
                   canonical=info.canonical, meta_robots=info.meta_robots,
                   hreflang=info.hreflang, word_count=len(info.tokens),
                   images_missing_alt=info.images_missing_alt,
                   images_missing_dimensions=info.images_missing_dimensions)
        res.tokens[url] = info.tokens
        res.content_hashes[url] = info.content_hash
        if self.extractors:
            self._extract(rec, rendered_html)
        page_nofollow = any(t in ("nofollow", "none") for t in robots_directives(rec))
        followable = []
        for link in info.links:
            internal = same_site(link.target, self.site_host)
            if len(res.links) < MAX_LINKS_TOTAL:
                res.links.append({"source": url, "target": link.target, "text": link.text,
                                  "rel": link.rel, "internal": internal})
            else:
                res.links_truncated = True
            if internal and not page_nofollow and "nofollow" not in link.rel:
                followable.append(link.target)
        # hreflang alternates on this site are crawled too, so they can be checked
        followable += [a["href"] for a in info.hreflang
                       if a["href"] and same_site(a["href"], self.site_host)]
        if info.canonical and same_site(info.canonical, self.site_host):
            followable.append(info.canonical)     # so the canonical target can be checked
        return followable

    def _extract(self, rec: dict, html: str) -> None:
        """CSS, XPath and regex all run in the killable worker with a per-page budget."""
        values: dict = {}
        errors: dict = {}
        for ex in self.extractors:
            if self.extract_timeouts.get(ex.name, 0) >= MAX_EXTRACT_TIMEOUTS:
                values[ex.name] = None
                errors[ex.name] = "disabled-after-timeouts"
                continue
            try:
                found = self.extract_runner.run(ex.kind, ex.expr, html)
            except RuntimeError as exc:
                values[ex.name] = None
                errors[ex.name] = clean(exc, 120)
                continue
            values[ex.name] = found
            if found is None:
                errors[ex.name] = "timeout"
                self.extract_timeouts[ex.name] = self.extract_timeouts.get(ex.name, 0) + 1
        rec["extract"] = values
        if errors:
            rec["extract_errors"] = errors

    # --- redirects ----------------------------------------------------------------------

    def _follow(self, url: str, resp: Response, depth: int) -> list[str]:
        """Follow ``url``'s redirect chain hop by hop, re-validating every hop."""
        res, cfg = self.result, self.cfg
        chain = [{"url": url, "status": resp.status}]
        current, location = url, self.locations.get(url)
        result, final, hops, targets = "ok", url, 0, []
        while True:
            if not location:
                result = "no-location"
                break
            nxt = normalize(location, current)
            if nxt is None:
                result, final = "invalid-location", clean(location, 300)
                break
            hops += 1
            final = nxt
            if any(h["url"] == nxt for h in chain):
                result = "loop"
                break
            if hops > cfg.max_redirects:
                result = "too-many-hops"
                break
            if not same_site(nxt, self.site_host):
                result = "offsite"
                break
            if not self.gate.allowed(nxt):
                result = "blocked-by-robots"
                break
            res.redirect_edges.append((current, nxt))
            rec = res.records.get(nxt)
            if rec is None:
                if len(res.records) >= cfg.max_urls:
                    res.exhausted = res.exhausted or "max-urls"
                    result = "budget"
                    break
                hop = self._get(nxt)
                if hop is None:
                    result = "budget"
                    break
                if hop.blocked:
                    result = "blocked-by-policy"
                    break
                self.queued.add(nxt)
                targets += self._process(nxt, hop, depth + hops, "redirect")
                rec = res.records[nxt]
            chain.append({"url": nxt, "status": rec["status"]})
            if not 300 <= rec["status"] < 400:
                break
            current, location = nxt, self.locations.get(nxt)
        res.records[url]["redirect"] = {"chain": chain, "hops": hops, "result": result,
                                        "final_url": final}
        return targets

    # --- optional external link check ---------------------------------------------------

    def _check_external(self) -> None:
        res, cfg = self.result, self.cfg
        per_host: dict[str, int] = {}
        gates: dict[str, RobotsGate | None] = {}
        seen: set[str] = set()
        for link in res.links:
            target = link["target"]
            if link["internal"] or target in seen or len(res.external) >= MAX_EXTERNAL_TOTAL:
                continue
            seen.add(target)
            host = host_of(target)
            if per_host.get(host, 0) >= cfg.external_per_host:
                continue
            per_host[host] = per_host.get(host, 0) + 1
            if host not in gates:
                robots = self._get(f"{origin(target)}/robots.txt", MAX_ROBOTS_BYTES)
                if robots is None:
                    return
                gates[host] = None if robots.blocked else \
                    RobotsGate.from_response(robots.status, robots.text())
            if gates[host] is None:                 # the host itself is refused (SSRF)
                res.external.append({"url": target, "status": None,
                                     "result": "blocked-by-policy"})
                continue
            if not gates[host].allowed(target):
                res.external.append({"url": target, "status": None,
                                     "result": "blocked-by-robots"})
                continue
            resp = self._get(target, EXTERNAL_MAX_BYTES)
            if resp is None:
                return
            res.external.append({
                "url": target, "status": resp.status,
                "result": "blocked-by-policy" if resp.blocked else
                ("error" if resp.status == 0 else "ok"),
                "error": resp.error})


def _tokens(value: str | None) -> list[str]:
    """Robots directives from a meta robots / X-Robots-Tag value; an ``agent:`` prefix
    (``googlebot: noindex``) is dropped."""
    if not value:
        return []
    out = []
    for part in value.replace(";", ",").split(","):
        token = part.rsplit(":", 1)[-1].strip().lower()
        if token:
            out.append(token)
    return out


def robots_directives(rec: dict) -> list[str]:
    return _tokens(rec.get("meta_robots")) + _tokens(rec.get("x_robots_tag"))
