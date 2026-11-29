"""A 55-page fixture site for `omnirank crawl`, served by an in-process httpx.MockTransport.

Every expected count in tests/test_crawl_fixture.py is worked out BY HAND from the page
list below (see the comments there); nothing is derived from the crawler's own output.

Layout (host https://site.test):

  /                home: 12 internal link targets, 1 external link, a mailto, 2 images
  /about           links to /gone (404)
  /blog/           links to /blog/post-1 .. /blog/post-20
  /blog/post-k     header h1 "Post k", nav back to /blog/ and to post-(k+1);
                   <main> holds 60 words unique to the post, except:
                     post-20: <main> identical to post-1, <title> "Post 1"  (exact duplicate)
                     post-19: <main> = post-2's first 58 words + 2 new words (near duplicate)
                     post-3 and post-4 share one meta description
  /products/       links to /products/item-1 .. item-15; item-15 is noindex
  /en/ /bn/        reciprocal hreflang pair (+ x-default)
  /en/guide        hreflang bn -> /bn/guide (no return link) and an invalid code "english"
  /bn/guide        no hreflang
  /discontinued    200 with the title "Page not found" (soft 404)
  /old             301 -> /about
  /chain-1..3      301 -> 301 -> 301 -> /about (3 hops)
  /loop-a, /loop-b 302 loop
  /missing /gone   404, /error 500
  /private/secret  disallowed by robots.txt (never fetched)
  /orphan-1, -2    only in the sitemap
"""
from __future__ import annotations

import httpx

HOST = "https://site.test"
PUBLIC_IP = "93.184.216.34"


def _words(prefix: str, n: int) -> list[str]:
    return [f"{prefix}w{i}" for i in range(n)]


def _page(title: str, body: str, *, head: str = "", lang: str = "en") -> str:
    return (f"<!doctype html><html lang='{lang}'><head><meta charset='utf-8'>"
            f"<title>{title}</title>{head}</head><body>{body}</body></html>")


def _desc(text: str) -> str:
    return f"<meta name='description' content='{text}'>"


def build_site() -> dict[str, tuple[int, dict[str, str], str]]:
    html = {"content-type": "text/html; charset=utf-8"}
    pages: dict[str, tuple[int, dict[str, str], str]] = {}

    def add(path: str, body: str, status: int = 200, headers: dict | None = None) -> None:
        pages[path] = (status, headers or html, body)

    home_links = ["/about", "/blog/", "/products/", "/en/", "/bn/", "/old", "/chain-1",
                  "/loop-a", "/missing", "/error", "/discontinued", "/private/secret"]
    anchors = "".join(f"<a href='{p}'>to {p}</a> " for p in home_links)
    add("/", _page("Home", (
        "<header><h1>Welcome</h1></header>"
        f"<nav>{anchors}<a href='https://external.test/x' rel='nofollow noopener'>ext</a>"
        "<a href='mailto:hi@site.test'>mail</a><a href='#top'>top</a></nav>"
        "<main><p>home page text with several distinct words here</p>"
        "<img src='/a.png' width='10' height='10'>"
        "<img src='/b.png' alt='b picture'></main>"), head=_desc("Home page")))
    add("/about", _page("About", "<h1>About</h1><main><p>about us text"
                                 " <a href='/gone'>gone link</a></p></main>",
                        head=_desc("About us")
                        + "<link rel='canonical' href='https://site.test/about'>"))

    posts = "".join(f"<a href='/blog/post-{k}'>Post {k}</a>" for k in range(1, 21))
    add("/blog/", _page("Blog", f"<h1>Blog</h1><main><p>blog index</p>{posts}</main>",
                        head=_desc("Blog index")))
    for k in range(1, 21):
        words = _words(f"p{k}", 60)
        title, desc = f"Post {k}", f"Description of post {k}"
        if k == 20:
            words, title = _words("p1", 60), "Post 1"
        if k == 19:
            words = _words("p2", 58) + ["zz1", "zz2"]
        if k in (3, 4):
            desc = "Shared description"
        nav = "<a href='/blog/'>Back to blog</a>"
        if k < 20:
            nav += f" <a href='/blog/post-{k + 1}'>Next</a>"
        add(f"/blog/post-{k}", _page(title, (
            f"<header><h1>Post {k}</h1></header><nav>{nav}</nav>"
            f"<main><p>{' '.join(words)}</p></main>"), head=_desc(desc)))

    items = "".join(f"<a href='/products/item-{k}'>Item {k}</a>" for k in range(1, 16))
    add("/products/", _page("Products", f"<h1>Products</h1><main>{items}</main>",
                            head=_desc("All products")))
    for k in range(1, 16):
        head = _desc(f"Item {k} description")
        if k == 15:
            head += "<meta name='robots' content='noindex'>"
        add(f"/products/item-{k}", _page(f"Item {k}", (
            f"<h1>Item {k}</h1><a href='/products/'>All products</a>"
            f"<main><p>{' '.join(_words(f'i{k}', 30))}</p>"
            f"<span class='price'>${k}.99</span><span class='sku'>SKU-{k}</span>"
            "<p>Released 2024</p></main>"), head=head))

    def alt(lang: str, href: str) -> str:
        return f"<link rel='alternate' hreflang='{lang}' href='{href}'>"

    add("/en/", _page("English home", "<h1>English</h1><main><p>english landing words"
                      "</p><a href='/en/guide'>guide</a></main>",
                      head=alt("en", f"{HOST}/en/") + alt("bn", f"{HOST}/bn/")
                      + alt("x-default", f"{HOST}/en/") + _desc("English landing")))
    add("/bn/", _page("বাংলা হোম", "<h1>বাংলা</h1><main><p>এটি বাংলা ভাষার একটি পাতা"
                      "</p><a href='/bn/guide'>গাইড</a></main>",
                      head=alt("bn", f"{HOST}/bn/") + alt("en", f"{HOST}/en/")
                      + _desc("বাংলা পাতা"), lang="bn"))
    add("/en/guide", _page("English guide", "<h1>Guide</h1><main><p>guide in english"
                           "</p></main>",
                           head=alt("en", f"{HOST}/en/guide") + alt("bn", f"{HOST}/bn/guide")
                           + alt("english", f"{HOST}/en/guide") + _desc("Guide")))
    add("/bn/guide", _page("বাংলা গাইড", "<h1>গাইড</h1><main><p>বাংলা গাইড পাতা</p>"
                           "</main>", head=_desc("গাইড"), lang="bn"))
    add("/discontinued", _page("Page not found", "<h1>Sorry</h1><main><p>this product"
                               " was discontinued</p></main>", head=_desc("Gone")))

    def redirect(path: str, to: str, status: int = 301) -> None:
        pages[path] = (status, {"location": to, "content-type": "text/html"}, "")

    redirect("/old", "/about")
    redirect("/chain-1", "/chain-2")
    redirect("/chain-2", "https://site.test/chain-3")
    redirect("/chain-3", "/about")
    redirect("/loop-a", "/loop-b", 302)
    redirect("/loop-b", "/loop-a", 302)
    add("/missing", _page("Not here", "<h1>404</h1>"), status=404)
    add("/gone", _page("Not here", "<h1>404</h1>"), status=404)
    add("/error", _page("Server error", "<h1>500</h1>"), status=500)
    add("/private/secret", _page("Secret", "<h1>secret</h1>"))
    for k in (1, 2):
        add(f"/orphan-{k}", _page(f"Orphan {k}", (
            f"<h1>Orphan {k}</h1><main><p>orphan {k} unique words only here</p>"
            "<a href='/'>home</a></main>"), head=_desc(f"Orphan {k}")))

    pages["/robots.txt"] = (200, {"content-type": "text/plain"},
                            ("User-agent: *\nDisallow: /private/\n\n"
                            f"Sitemap: {HOST}/sitemap.xml\n"))
    in_sitemap = (["/", "/about", "/blog/", "/products/", "/orphan-1", "/orphan-2",
                   "/en/", "/bn/"] + [f"/blog/post-{k}" for k in range(1, 11)])
    locs = "".join(f"<url><loc>{HOST}{p}</loc></url>" for p in in_sitemap)
    locs += "<url><loc>https://other.test/x</loc></url>"
    pages["/sitemap.xml"] = (200, {"content-type": "application/xml"},
                             ("<?xml version='1.0' encoding='UTF-8'?><urlset xmlns="
                             f"'http://www.sitemaps.org/schemas/sitemap/0.9'>{locs}</urlset>"))
    return pages


class SiteTransport(httpx.MockTransport):
    """Serves a page dict for one host; records every request path in `requests`."""

    def __init__(self, pages: dict, host: str = "site.test"):
        self.pages = pages
        self.host = host
        self.requests: list[str] = []
        self.user_agents: set[str] = set()
        super().__init__(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.raw_path.decode("ascii")
        self.requests.append(f"{request.url.host}{path}")
        self.user_agents.add(request.headers.get("user-agent", ""))
        if request.url.host != self.host or path not in self.pages:
            return httpx.Response(404, headers={"content-type": "text/html"},
                                  text="<html><title>404</title><h1>Not found</h1></html>")
        status, headers, body = self.pages[path]
        return httpx.Response(status, headers=headers, text=body)


def public_resolver(host: str) -> list[str]:
    return [PUBLIC_IP]
