"""A small in-memory WordPress REST server for respx (no network).

It models what the connector relies on, including the unfriendly parts:

* ``/wp-json/`` index with ``namespaces``;
* ``GET /wp/v2/<type>`` lists (``page``/``per_page``; page past the end -> 400
  ``rest_post_invalid_page_number``) and ``GET /wp/v2/<type>/<id>`` (``context=edit``);
* ``POST /wp/v2/<type>/<id>``: ``meta`` keys that are NOT registered are silently
  discarded (2xx, nothing changes -- what core does for unknown keys); AIOSEO's
  ``aioseo_meta_data`` is applied when the plugin is ``aioseo``;
* Basic auth is checked (401 otherwise); every request is recorded.
"""
from __future__ import annotations

import base64
import copy
import json
import re

import httpx

SITE = "https://example.com"
USER = "editor"
PASSWORD = "abcd EFGH ijkl MNOP qrst UVWX"   # Application Password shape (spaces allowed)

YOAST_KEYS = ("_yoast_wpseo_title", "_yoast_wpseo_metadesc", "_yoast_wpseo_canonical")
RANKMATH_KEYS = ("rank_math_title", "rank_math_description", "rank_math_canonical_url")


def _post(pid: int, ptype: str, slug: str, base: str = SITE) -> dict:
    return {"id": pid, "type": "post" if ptype == "posts" else "page",
            "status": "publish", "link": f"{base}/{slug}/",
            "modified_gmt": "2026-11-01T00:00:00", "title": {"raw": slug.title(),
                                                           "rendered": slug.title()},
            "content": {"raw": "<p>body</p>", "rendered": "<p>body</p>"}, "meta": {}}


class FakeWP:
    def __init__(self, plugin: str | None = "yoast", *, registered: bool = True,
                 base: str = SITE, posts: int = 3, pages: int = 1):
        self.plugin = plugin
        self.base = base
        self.items: dict[tuple[str, int], dict] = {}
        for i in range(1, posts + 1):
            self.items[("posts", i)] = _post(i, "posts", f"post-{i}", base)
        for i in range(1, pages + 1):
            self.items[("pages", 100 + i)] = _post(100 + i, "pages", f"page-{i}", base)
        keys = {"yoast": YOAST_KEYS, "rankmath": RANKMATH_KEYS}.get(plugin or "", ())
        for item in self.items.values():
            if registered and keys:
                item["meta"] = {k: "" for k in keys}
            if plugin == "aioseo":
                item["aioseo_meta_data"] = {"title": "", "description": ""}
        self.requests: list[httpx.Request] = []
        self.hostile: dict = {}            # (method, path) -> httpx.Response
        self.after_get: dict = {}          # hook: (type, id) -> callable(item)

    # --- helpers for tests -------------------------------------------------------------
    def item(self, ptype: str, pid: int) -> dict:
        return self.items[(ptype, pid)]

    def writes(self) -> list[httpx.Request]:
        return [r for r in self.requests if r.method == "POST"]

    def _view(self, item: dict) -> dict:
        out = copy.deepcopy(item)
        meta = item.get("meta") or {}
        if self.plugin == "yoast":
            out["yoast_head_json"] = {
                "title": meta.get("_yoast_wpseo_title") or f"{item['title']['raw']} - Site",
                "description": meta.get("_yoast_wpseo_metadesc", ""),
                "canonical": meta.get("_yoast_wpseo_canonical") or item["link"],
                "robots": {"index": "index", "follow": "follow"},
                "schema": {"@context": "https://schema.org", "@graph": []}}
        if self.plugin == "aioseo":
            data = item.get("aioseo_meta_data") or {}
            out["aioseo_head_json"] = {"title": data.get("title", ""),
                                       "description": data.get("description", "")}
        return out

    # --- router --------------------------------------------------------------------------
    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        key = (request.method, path)
        if key in self.hostile:
            resp = self.hostile[key]
            return resp(request) if callable(resp) else resp
        expected = "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()
        if request.headers.get("Authorization") != expected:
            return httpx.Response(401, json={"code": "rest_not_logged_in",
                                             "message": "You are not currently logged in."})
        prefix = httpx.URL(self.base).path.rstrip("/")
        rel = path.removeprefix(prefix)
        if rel in ("/wp-json/", "/wp-json"):
            ns = ["oembed/1.0", "wp/v2"]
            ns += {"yoast": ["yoast/v1"], "rankmath": ["rankmath/v1"],
                   "aioseo": ["aioseo/v1"]}.get(self.plugin or "", [])
            return httpx.Response(200, json={"name": "Site", "namespaces": ns})
        m = re.fullmatch(r"/wp-json/wp/v2/(posts|pages)", rel)
        if m and request.method == "GET":
            ptype = m.group(1)
            page = int(request.url.params.get("page", "1"))
            per = int(request.url.params.get("per_page", "10"))
            rows = [self._view(v) for (t, _), v in sorted(self.items.items()) if t == ptype]
            chunk = rows[(page - 1) * per: page * per]
            if page > 1 and not chunk:
                return httpx.Response(400, json={"code": "rest_post_invalid_page_number",
                                                 "message": "The page number requested is "
                                                            "larger than the number of pages "
                                                            "available."})
            return httpx.Response(200, json=chunk)
        m = re.fullmatch(r"/wp-json/wp/v2/(posts|pages)/(\d+)", rel)
        if m:
            ptype, pid = m.group(1), int(m.group(2))
            item = self.items.get((ptype, pid))
            if item is None:
                return httpx.Response(404, json={"code": "rest_post_invalid_id",
                                                 "message": "Invalid post ID."})
            if request.method == "GET":
                view = self._view(item)
                hook = self.after_get.get((ptype, pid))
                if hook:
                    hook(item)
                return httpx.Response(200, json=view)
            if request.method == "POST":
                body = json.loads(request.content or b"{}")
                for name, value in (body.get("meta") or {}).items():
                    if name in item.get("meta", {}):      # unregistered: silently ignored
                        item["meta"][name] = value
                if self.plugin == "aioseo" and isinstance(body.get("aioseo_meta_data"), dict):
                    item["aioseo_meta_data"].update(body["aioseo_meta_data"])
                for other in ("title", "content", "status"):
                    if other in body:
                        item[other] = body[other]
                return httpx.Response(200, json=self._view(item))
        return httpx.Response(404, json={"code": "rest_no_route", "message": "No route"})
