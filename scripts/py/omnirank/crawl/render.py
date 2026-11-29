"""Optional JavaScript rendering (``omnirank crawl --render --render-trusted-site``).

The crawler only depends on the small ``Renderer`` interface below; unit tests use a fake
browser that sends its sub-requests through the REAL ``SubrequestGuard``. The Playwright
implementation is used ONLY if the ``playwright`` package happens to be importable --
OmniRank does not depend on it -- and it has NOT been run against a real browser in this
repository (see docs/crawl.md, "Manual check: --render").

How the browser is kept in bounds:

* The page document is served from the HTML the crawler already fetched.
* EVERY other request the page makes is answered from Python by ``SubrequestGuard``,
  which uses the crawl's own fetch path (egress policy with the connect-time address
  check, rate limit, byte cap, robots.txt, same-site rule). The browser never opens a
  connection itself: ``route.continue_()`` and ``route.fetch()`` are never called.
* Only http(s) GET requests to the crawled host are answered; everything else -- other
  hosts, other methods, ``ws:``/``wss:``/``blob:``/``data:``/``ftp:`` URLs, WebSocket and
  EventSource requests, and any request the browser made by following a redirect -- is
  aborted. A 3xx is handed back to the browser as-is and NOT followed by the crawler;
  if the browser follows it, that new request carries ``redirected_from`` and is aborted.
* WebSockets are also refused through ``context.route_web_socket`` where Playwright has it,
  service workers are blocked and WebRTC is limited by launch flags (see below).

Remaining gaps (documented, NOT RUN): Chromium may still resolve host names itself (for
example for prefetch/preconnect hints), and launch-flag behaviour depends on the Chromium
version. That is why ``--render`` needs the explicit ``--render-trusted-site`` flag.
"""
from __future__ import annotations

import importlib.util
from collections.abc import Callable
from typing import Protocol

from ..fetch import USER_AGENT
from .text import clean
from .urls import normalize, same_site

INSTALL_HINT = ("JavaScript rendering needs Playwright, which OmniRank does not install: "
                "pip install playwright && playwright install chromium "
                "(then re-run with --render --render-trusted-site). Without --render the "
                "crawl reads raw HTML.")
TRUSTED_HINT = ("--render runs the site's JavaScript in a headless browser; add "
                "--render-trusted-site to confirm you trust this site (see docs/crawl.md, "
                "'JavaScript rendering', for what is and is not contained)")
MAX_RENDERED_CHARS = 5_000_000
LAUNCH_ARGS = ["--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
               "--webrtc-ip-handling-policy=disable_non_proxied_udp",
               "--disable-background-networking", "--dns-prefetch-disable",
               "--no-pings"]
_DROP_HEADERS = ("content-encoding", "content-length", "transfer-encoding", "connection",
                 "set-cookie", "keep-alive")


class RenderUnavailable(RuntimeError):
    pass


class Renderer(Protocol):
    def render(self, url: str, html: str) -> str: ...

    def close(self) -> None: ...


class SubrequestGuard:
    """Answers a browser route from the crawl's own fetch path, or aborts it."""

    def __init__(self, fetch: Callable[[str], object], site_host: str):
        self._fetch = fetch
        self._site_host = site_host

    def decide(self, request) -> str | None:
        """Why the request is refused, or None if it may be fetched."""
        url = str(request.url)
        if not url.lower().startswith(("http://", "https://")):
            return "scheme"
        if getattr(request, "redirected_from", None) is not None:
            return "redirect"
        if str(request.method).upper() != "GET":
            return "method"
        if str(getattr(request, "resource_type", "")).lower() in ("websocket", "eventsource"):
            return "resource-type"
        target = normalize(url)
        if target is None or not same_site(target, self._site_host):
            return "other-host"
        return None

    def handle(self, route) -> None:
        if self.decide(route.request) is not None:
            route.abort()
            return
        resp = self._fetch(str(route.request.url))
        if resp is None or resp.skipped:
            route.abort()
            return
        headers = {k: clean(v, 2000) for k, v in resp.headers.items()
                   if k.lower() not in _DROP_HEADERS}
        route.fulfill(status=resp.status, headers=headers, body=resp.body)


def playwright_renderer(*, timeout: float = 15.0) -> Renderer:
    if importlib.util.find_spec("playwright") is None:
        raise RenderUnavailable(INSTALL_HINT)
    return PlaywrightRenderer(timeout=timeout)


class PlaywrightRenderer:                       # pragma: no cover - NOT RUN (no browser)
    def __init__(self, *, timeout: float = 15.0):
        from playwright.sync_api import sync_playwright

        self._timeout_ms = int(timeout * 1000)
        self._guard: SubrequestGuard | None = None
        self._pw = sync_playwright().start()
        try:
            self._browser = self._pw.chromium.launch(args=LAUNCH_ARGS)
            self._context = self._browser.new_context(user_agent=USER_AGENT,
                                                      service_workers="block")
            self._context.route("**/*", self._route)
            route_ws = getattr(self._context, "route_web_socket", None)
            if route_ws is not None:
                route_ws("**/*", lambda ws: ws.close())
        except Exception:
            self._pw.stop()
            raise

    def bind(self, guard: SubrequestGuard) -> None:
        self._guard = guard

    def _route(self, route) -> None:
        if self._guard is None:
            route.abort()
            return
        self._guard.handle(route)

    def render(self, url: str, html: str) -> str:
        page = self._context.new_page()
        try:
            page.route(url, lambda route: route.fulfill(
                status=200, body=html, content_type="text/html; charset=utf-8"))
            page.goto(url, wait_until="networkidle", timeout=self._timeout_ms)
            return page.content()[:MAX_RENDERED_CHARS]
        finally:
            page.close()

    def close(self) -> None:
        try:
            self._browser.close()
        finally:
            self._pw.stop()
