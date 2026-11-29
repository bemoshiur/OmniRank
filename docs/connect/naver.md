# Naver Search Advisor helper (`omnirank connect naver`)

New in v0.5.0. Naver matters mainly for sites with **Korea-facing audiences** (Korean-language
content, Korean users). For other audiences it is optional.

**There is no Naver API in this connector.** No official API for site verification, sitemap
or RSS submission was found, and Naver's own pages (`searchadvisor.naver.com`) could not be
fetched from the environment this was built in (2026-11-29). So `connect naver`:

- never calls any Naver endpoint and needs no credential;
- prints the console steps (`checklist`);
- inspects your own files offline (`check`).

Everything about Naver's console (menu names, the crawler tokens, the verification meta tag
name) comes from third-party guides found by search (not from the project spec or Naver) and is marked
**UNVERIFIED** in the output. Do not treat it as Naver documentation; confirm in the console.

## Commands

```bash
omnirank connect naver checklist --site https://example.com [--json]
omnirank connect naver check [--root .] [--sitemap PATH] [--robots PATH] [--file page.html ...] [--confine] [--json]
```

`checklist` prints: open the console and add the site; verify ownership with the HTML tag
`<meta name="naver-site-verification" content="<code from the console>" />` in `<head>` of
the home page or with the HTML file the console gives you; decide what robots.txt says for
Naver's crawler; submit the sitemap; submit an RSS/Atom feed; read status in the console.
OmniRank cannot do these steps and cannot tell whether verification or collection succeeded.

`check` is an offline report (exit 1 when it has a warning or an error, otherwise 0). Each
finding has an id, severity and one of OmniRank's evidence tags (`[standard]`, `[guideline]`,
`[correlational]`, `[experimental]`; OmniRank's own reading limits are `[guideline]`, unproven
signals and the unverified crawler names are `[experimental]`):

| Check | What it reads |
|---|---|
| Sitemap | `sitemap.xml` in the root or a common output folder (or `--sitemap`): well-formed XML, `<urlset>`/`<sitemapindex>` root and the sitemap namespace, at most 50,000 entries and 50 MB (the [sitemaps.org](https://www.sitemaps.org/protocol.html) limits; **UNVERIFIED** that Naver applies the same numbers), hosts used, `hreflang` values. A file with a DOCTYPE or ENTITY declaration is refused, not parsed, whatever its encoding (UTF-8 and UTF-16 are decoded first through the shared `packs/xmlsafe` check; UTF-32 and undecodable bytes are refused); memory is bounded: finished elements are released as the file is streamed and at most 2,000,000 elements are read; symlinks are not followed; `.gz` files are not opened; parsing stops after 20 s |
| robots.txt | What the file says for the names `Yeti` and `NaverBot` for `/` (explicit group, wildcard group or none). **UNVERIFIED tokens:** Naver's own documentation could not be read and the project spec does not name them; they come from third-party crawler directories ([51Degrees](https://51degrees.com/blog/naver-crawlers-2026), [Dark Visitors](https://darkvisitors.com/agents/yeti-by-naver), [Known Agents](https://knownagents.com/agents/yeti), found 2026-11-29; one of them even claims Yeti ignores robots.txt). Every token line carries the evidence tag `[experimental]` (text output adds `(UNVERIFIED token)`; JSON has `"token_verified": false`). It reports; it never says whether to allow or block. A blocked token is an `info` finding (it does not make `check` exit 1) |
| HTML | `lang`, `hreflang` `ko`, feed links (`<link rel="alternate" type="application/rss+xml">`), whether the `naver-site-verification` meta is present. Bounded: 5,000 files, 5 MB each, 20 s, no symlinks, no `node_modules` |

### Paths and `--confine`

By default `--sitemap`, `--robots` and `--file` read any local file you name, like any local
CLI. `--confine` refuses a path outside `--root` or reached through a symlink (checked per
component), and `naver.readiness(..., confine=True)` is the same for callers. **Anything that
exposes `check` to an untrusted caller, such as an MCP server, must use it.**

The Korean-language signal is `[experimental]` and only informational: a site without Korean
content has no reason to add one. A missing feed is informational too. A missing sitemap is a
warning. Nothing here predicts ranking, and a clean report does not mean Naver has collected
or indexed anything.

## Manual smoke test (NOT RUN)

Not run from this repository: there is no Naver account here and no Naver API is used.

1. `omnirank connect naver checklist --site https://your-site` and compare each step with
   the current Naver Search Advisor help; note any menu name or token that differs and fix
   `constants.py`/this page.
2. In the console, add the site and verify it with the tag or file; confirm in the console
   that it shows as verified.
3. `omnirank connect naver check --root <built site folder>`; fix findings you agree with.
4. Submit the sitemap (and a feed if you have one) in the console and read the status there.
5. Check the robots.txt report against the crawler names in Naver's own help (they are UNVERIFIED here).
