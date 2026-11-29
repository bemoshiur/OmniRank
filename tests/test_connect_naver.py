"""Naver Search Advisor helper: no official API was found, so `connect naver` is a guided
checklist plus an OFFLINE readiness report (sitemap, robots.txt, feed, ko signals). It never
calls a Naver endpoint, never recommends allowing or blocking a crawler. Evidence-tagged."""
import time

import pytest
import respx
from omnirank.connect import naver

SM_NS = "http://www.sitemaps.org/schemas/sitemap/0.9"


@pytest.fixture(autouse=True)
def no_network():
    with respx.mock(assert_all_called=False):
        yield                     # any HTTP call raises: nothing here may reach the network


def write(path, text):
    path.write_text(text, encoding="utf-8")
    return path


def urlset(n, host="example.com", extra=""):
    body = "".join(f"<url><loc>https://{host}/p{i}</loc></url>" for i in range(n))
    return f'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="{SM_NS}"{extra}>{body}</urlset>'


def ids(findings):
    return {f["id"] for f in findings}


# --- checklist ----------------------------------------------------------------------------------

def test_checklist_has_the_documented_steps_and_marks_unverified():
    c = naver.checklist("https://example.com/")
    text = naver.format_checklist(c)
    for needle in ('<meta name="naver-site-verification" content="', "sitemap", "RSS",
                   "robots.txt", "Yeti", "NaverBot", "Korea", "UNVERIFIED", "50,000",
                   "https://example.com/sitemap.xml"):
        assert needle in text, needle
    assert "no official naver api" in text.lower()
    assert [s["id"] for s in c["steps"]][:2] == ["console", "verify"]


def test_checklist_never_claims_verification_or_ranking():
    low = naver.format_checklist(naver.checklist(None)).lower()
    for phrase in ("is verified", "will rank", "guarantee", "should block", "should allow",
                   "we recommend blocking", "we recommend allowing"):
        assert phrase not in low


def test_checklist_without_site_uses_placeholders():
    text = naver.format_checklist(naver.checklist(None))
    assert "https://<your-host>/sitemap.xml" in text


@pytest.mark.parametrize("site", ["ftp://x.com", "https://u@x.com/", "https://x.com/\n",
                                  "x.com", "https://x.com/a?b", "https://"])
def test_checklist_rejects_bad_site(site):
    with pytest.raises(naver.NaverError):
        naver.checklist(site)


def test_checklist_idna_and_bengali_safe():
    text = naver.format_checklist(naver.checklist("https://বাংলা.com"))
    assert "xn--" in text


def test_checklist_calls_no_network():
    naver.checklist("https://example.com")       # respx.mock fixture would raise on any request


# --- sitemap ------------------------------------------------------------------------------------

def test_sitemap_ok(tmp_path):
    p = write(tmp_path / "sitemap.xml", urlset(3))
    res = naver.check_sitemap(p)
    assert res["facts"]["urls"] == 3 and res["facts"]["kind"] == "urlset"
    assert not [f for f in res["findings"] if f["severity"] in ("error", "warning")]


def test_sitemap_exactly_50000_ok_50001_error(tmp_path):
    ok = naver.check_sitemap(write(tmp_path / "a.xml", urlset(50_000)))
    assert not [f for f in ok["findings"] if f["severity"] == "error"]
    bad = naver.check_sitemap(write(tmp_path / "b.xml", urlset(50_001)))
    f = next(f for f in bad["findings"] if f["id"] == "naver.sitemap.too-many-urls")
    assert f["severity"] == "error" and f["evidence"] == "[standard]"
    assert bad["facts"]["urls"] > 50_000


def test_sitemap_size_cap_is_checked_before_parsing(tmp_path, monkeypatch):
    p = write(tmp_path / "s.xml", urlset(2))
    monkeypatch.setattr(naver, "SITEMAP_MAX_BYTES", 10)
    res = naver.check_sitemap(p)
    assert "naver.sitemap.too-large" in ids(res["findings"])
    assert res["facts"]["urls"] is None


def test_sitemap_not_xml_and_wrong_root(tmp_path):
    assert "naver.sitemap.invalid-xml" in ids(naver.check_sitemap(
        write(tmp_path / "a.xml", "<urlset><url>"))["findings"])
    assert "naver.sitemap.not-a-sitemap" in ids(naver.check_sitemap(
        write(tmp_path / "b.xml", "<html></html>"))["findings"])
    assert "naver.sitemap.invalid-xml" in ids(naver.check_sitemap(
        write(tmp_path / "c.xml", ""))["findings"])


def test_sitemap_wrong_namespace_warns(tmp_path):
    p = write(tmp_path / "s.xml", '<urlset xmlns="http://example.com/x"><url><loc>https://a.com/</loc></url></urlset>')
    res = naver.check_sitemap(p)
    assert "naver.sitemap.namespace" in ids(res["findings"])


def test_sitemap_index_counts_children(tmp_path):
    p = write(tmp_path / "i.xml", f'<sitemapindex xmlns="{SM_NS}"><sitemap><loc>https://a.com/1.xml</loc></sitemap><sitemap><loc>https://a.com/2.xml</loc></sitemap></sitemapindex>')
    res = naver.check_sitemap(p)
    assert res["facts"]["kind"] == "sitemapindex" and res["facts"]["urls"] == 2


def test_sitemap_doctype_entities_are_refused_not_expanded(tmp_path):
    bomb = ('<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY a "aaaaaaaaaa">'
            '<!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">]>'
            f'<urlset xmlns="{SM_NS}"><url><loc>&b;</loc></url></urlset>')
    start = time.monotonic()
    res = naver.check_sitemap(write(tmp_path / "s.xml", bomb))
    assert time.monotonic() - start < 2
    assert "naver.sitemap.doctype" in ids(res["findings"])


def test_sitemap_xxe_file_is_not_read(tmp_path):
    secret = write(tmp_path / "secret.txt", "TOP-SECRET-VALUE")
    xml = (f'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY e SYSTEM "file://{secret}">]>'
           f'<urlset xmlns="{SM_NS}"><url><loc>&e;</loc></url></urlset>')
    res = naver.check_sitemap(write(tmp_path / "s.xml", xml))
    assert "TOP-SECRET-VALUE" not in repr(res)


def test_sitemap_hosts_and_hreflang_ko_signal(tmp_path):
    body = (f'<urlset xmlns="{SM_NS}" xmlns:xhtml="http://www.w3.org/1999/xhtml">'
            '<url><loc>https://a.com/</loc><xhtml:link rel="alternate" hreflang="ko-KR" href="https://a.com/ko/"/>'
            '<xhtml:link rel="alternate" hreflang="en" href="https://a.com/"/></url>'
            '<url><loc>https://b.com/x</loc></url></urlset>')
    res = naver.check_sitemap(write(tmp_path / "s.xml", body))
    assert res["facts"]["hosts"] == ["a.com", "b.com"]
    assert res["facts"]["hreflang"] == ["en", "ko-KR"]
    assert "naver.sitemap.multiple-hosts" in ids(res["findings"])


def test_sitemap_bengali_and_korean_urls_ok(tmp_path):
    p = write(tmp_path / "s.xml", f'<urlset xmlns="{SM_NS}"><url><loc>https://a.com/বাংলা</loc></url><url><loc>https://a.com/한국어</loc></url></urlset>')
    assert naver.check_sitemap(p)["facts"]["urls"] == 2


def test_sitemap_time_budget(tmp_path, monkeypatch):
    p = write(tmp_path / "s.xml", urlset(5000))
    clock = iter(range(0, 10_000_000, 10))
    monkeypatch.setattr(naver.time, "monotonic", lambda: next(clock))
    res = naver.check_sitemap(p)
    assert "naver.sitemap.time-budget" in ids(res["findings"])


def test_sitemap_missing_and_symlink_and_gz(tmp_path):
    assert "naver.sitemap.unreadable" in ids(naver.check_sitemap(tmp_path / "no.xml")["findings"])
    real = write(tmp_path / "r.xml", urlset(1))
    link = tmp_path / "l.xml"
    link.symlink_to(real)
    assert "naver.sitemap.unreadable" in ids(naver.check_sitemap(link)["findings"])
    gz = tmp_path / "s.xml.gz"
    gz.write_bytes(b"\x1f\x8b")
    assert "naver.sitemap.gzip" in ids(naver.check_sitemap(gz)["findings"])


# --- robots -------------------------------------------------------------------------------------

def robots(tmp_path, text):
    return naver.check_robots(write(tmp_path / "robots.txt", text))


def test_robots_reports_per_token_without_advice(tmp_path):
    res = robots(tmp_path, "User-agent: Yeti\nDisallow: /\n\nUser-agent: *\nAllow: /\n"
                           "Sitemap: https://example.com/sitemap.xml\n")
    t = {x["token"]: x for x in res["facts"]["tokens"]}
    assert t["Yeti"]["allowed"] is False and t["Yeti"]["rule"] == "explicit"
    assert t["NaverBot"]["allowed"] is True and t["NaverBot"]["rule"] == "wildcard"
    assert res["facts"]["sitemaps"] == ["https://example.com/sitemap.xml"]
    f = next(f for f in res["findings"] if f["id"] == "naver.robots.blocks")
    low = f["message"].lower()
    assert "yeti" in low and "intended" in low
    for phrase in ("should", "recommend", "you must"):
        assert phrase not in low


def test_robots_open_and_default(tmp_path):
    res = robots(tmp_path, "User-agent: *\nDisallow: /private/\n")
    assert all(x["allowed"] for x in res["facts"]["tokens"])
    assert "naver.robots.blocks" not in ids(res["findings"])
    assert "naver.robots.no-sitemap" in ids(res["findings"])


def test_robots_blocks_everything_via_wildcard(tmp_path):
    res = robots(tmp_path, "User-agent: *\nDisallow: /\n")
    assert [x["allowed"] for x in res["facts"]["tokens"]] == [False, False]
    assert all(x["rule"] == "wildcard" for x in res["facts"]["tokens"])


def test_robots_missing_file_is_info_and_allow_all(tmp_path):
    res = naver.check_robots(tmp_path / "robots.txt")
    f = next(f for f in res["findings"] if f["id"] == "naver.robots.missing")
    assert f["severity"] == "info" and f["evidence"] == "[standard]"


def test_robots_size_cap_and_bad_bytes(tmp_path, monkeypatch):
    p = write(tmp_path / "robots.txt", "User-agent: *\nDisallow:\n" * 10)
    with monkeypatch.context() as m:
        m.setattr(naver, "MAX_ROBOTS_BYTES", 20)
        assert "naver.robots.too-large" in ids(naver.check_robots(p)["findings"])
    q = tmp_path / "r2.txt"
    q.write_bytes(b"User-agent: *\nDisallow: /\xff\xfe\n")
    assert naver.check_robots(q)["facts"]["tokens"]


def test_robots_case_insensitive_token(tmp_path):
    res = robots(tmp_path, "user-agent: yeti\ndisallow: /\n")
    t = {x["token"]: x for x in res["facts"]["tokens"]}
    assert t["Yeti"]["allowed"] is False


def test_robots_hostile_input_is_bounded(tmp_path):
    start = time.monotonic()
    robots(tmp_path, ("User-agent: *\n" + "Disallow: /" + "a*" * 5000 + "$\n") * 200)
    assert time.monotonic() - start < 5


# --- html signals -------------------------------------------------------------------------------

HTML_KO = ('<html lang="ko"><head><meta name="naver-site-verification" content="abc123"/>'
           '<link rel="alternate" type="application/rss+xml" href="/rss.xml">'
           '<link rel="alternate" hreflang="ko-KR" href="https://a.com/ko/"></head><body>안녕</body></html>')


def test_html_signals(tmp_path):
    write(tmp_path / "index.html", HTML_KO)
    write(tmp_path / "bn.html", '<html lang="bn"><head></head><body>নমস্কার</body></html>')
    res = naver.scan_html(tmp_path)
    f = res["facts"]
    assert f["files_scanned"] == 2 and f["lang_ko"] is True and f["hreflang_ko"] is True
    assert f["verification_meta_files"] == ["index.html"]
    assert f["feeds"] == ["/rss.xml"] and f["langs"] == {"bn": 1, "ko": 1}
    assert not res["findings"] or all(x["severity"] == "info" for x in res["findings"])


def test_html_no_feed_no_ko_are_info_findings(tmp_path):
    write(tmp_path / "index.html", "<html lang='en'><head></head></html>")
    res = naver.scan_html(tmp_path)
    got = {x["id"]: x for x in res["findings"]}
    assert got["naver.feed.none"]["severity"] == "info"
    assert got["naver.ko.none"]["evidence"] == "[experimental]"
    assert "regardless" in got["naver.ko.none"]["message"] or "only matters" in got["naver.ko.none"]["message"]


def test_html_scan_skips_symlinks_and_dependency_dirs(tmp_path):
    (tmp_path / "node_modules").mkdir()
    write(tmp_path / "node_modules" / "x.html", HTML_KO)
    real = write(tmp_path / "real.html", "<html lang='en'></html>")
    (tmp_path / "ln.html").symlink_to(real)
    res = naver.scan_html(tmp_path)
    assert res["facts"]["files_scanned"] == 1
    assert any("symlink" in s["reason"] for s in res["skipped"])


def test_html_scan_file_limit_and_size(tmp_path, monkeypatch):
    for i in range(5):
        write(tmp_path / f"{i}.html", "<html lang='en'></html>")
    monkeypatch.setattr(naver, "MAX_FILES", 3)
    res = naver.scan_html(tmp_path)
    assert res["facts"]["files_scanned"] == 3 and "naver.scan.truncated" in ids(res["findings"])
    monkeypatch.setattr(naver, "MAX_FILES", 100)
    monkeypatch.setattr(naver, "MAX_HTML_BYTES", 5)
    assert naver.scan_html(tmp_path)["facts"]["files_scanned"] == 0


def test_html_scan_time_budget(tmp_path, monkeypatch):
    for i in range(3):
        write(tmp_path / f"{i}.html", "<html lang='en'></html>")
    clock = iter(range(0, 10_000_000, 100))
    monkeypatch.setattr(naver.time, "monotonic", lambda: next(clock))
    assert "naver.scan.truncated" in ids(naver.scan_html(tmp_path)["findings"])


# --- readiness ----------------------------------------------------------------------------------

def test_readiness_autodetects_files_and_is_report_only(tmp_path):
    write(tmp_path / "sitemap.xml", urlset(2))
    write(tmp_path / "robots.txt", "User-agent: *\nAllow: /\nSitemap: https://example.com/sitemap.xml\n")
    write(tmp_path / "index.html", HTML_KO)
    res = naver.readiness(tmp_path)
    assert res["facts"]["sitemap"]["urls"] == 2
    assert res["facts"]["robots"]["tokens"]
    assert "does not call any Naver service" in res["note"]
    assert "ranking" in res["note"]
    for f in res["findings"]:
        assert f["evidence"] in ("[standard]", "[guideline]", "[experimental]")
        assert f["severity"] in ("info", "warning", "error")


def test_readiness_no_sitemap_is_a_warning(tmp_path):
    res = naver.readiness(tmp_path)
    f = next(f for f in res["findings"] if f["id"] == "naver.sitemap.missing")
    assert f["severity"] == "warning"


def test_readiness_explicit_paths_must_exist(tmp_path):
    with pytest.raises(naver.NaverError):
        naver.readiness(tmp_path, sitemap=tmp_path / "nope.xml")


def test_readiness_accepts_a_file_outside_root_only_when_explicit(tmp_path):
    root = tmp_path / "site"
    root.mkdir()
    other = write(tmp_path / "sm.xml", urlset(1))
    assert naver.readiness(root)["facts"]["sitemap"] is None
    assert naver.readiness(root, sitemap=other)["facts"]["sitemap"]["urls"] == 1


def test_autodetect_ignores_symlinked_candidates(tmp_path):
    real = write(tmp_path / "real.xml", urlset(1))
    (tmp_path / "sitemap.xml").symlink_to(real)
    assert naver.readiness(tmp_path)["facts"]["sitemap"] is None


def test_parser_options_alone_refuse_entities_and_network(tmp_path, monkeypatch):
    """Defence in depth: even if the DOCTYPE pre-check were bypassed, the XML parser must
    not expand entities or read files."""
    monkeypatch.setattr(naver.xmlsafe, "check_untrusted", lambda data: (None, ""))
    secret = write(tmp_path / "secret.txt", "TOP-SECRET-VALUE")
    xml = (f'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY e SYSTEM "file://{secret}">]>'
           f'<urlset xmlns="{SM_NS}"><url><loc>&e;</loc></url></urlset>')
    res = naver.check_sitemap(write(tmp_path / "s.xml", xml))
    assert "TOP-SECRET-VALUE" not in repr(res)


def test_counting_stops_one_past_the_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(naver, "SITEMAP_MAX_URLS", 3)
    res = naver.check_sitemap(write(tmp_path / "s.xml", urlset(10)))
    assert res["facts"]["urls"] == 4
    assert "naver.sitemap.too-many-urls" in ids(res["findings"])


def test_autodetect_ignores_candidates_reached_through_a_symlinked_directory(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    write(outside / "sitemap.xml", urlset(1))
    root = tmp_path / "site"
    root.mkdir()
    (root / "public").symlink_to(outside, target_is_directory=True)
    assert naver.readiness(root)["facts"]["sitemap"] is None


def test_feed_file_in_the_project_counts_as_a_feed(tmp_path):
    write(tmp_path / "index.html", "<html lang='ko'></html>")
    write(tmp_path / "rss.xml", "<rss/>")
    res = naver.readiness(tmp_path)
    assert "naver.feed.none" not in ids(res["findings"])
    assert res["facts"]["feed_files"] == ["rss.xml"]


def test_hreflang_ko_in_the_sitemap_counts_as_a_korean_signal(tmp_path):
    write(tmp_path / "index.html", "<html lang='en'></html>")
    write(tmp_path / "sitemap.xml",
          f'<urlset xmlns="{SM_NS}" xmlns:xhtml="http://www.w3.org/1999/xhtml"><url>'
          '<loc>https://a.com/</loc><xhtml:link rel="alternate" hreflang="ko" '
          'href="https://a.com/ko"/></url></urlset>')
    assert "naver.ko.none" not in ids(naver.readiness(tmp_path)["findings"])
    (tmp_path / "sitemap.xml").unlink()
    assert "naver.ko.none" in ids(naver.readiness(tmp_path)["findings"])


def test_blank_lang_attribute_is_not_a_language(tmp_path):
    write(tmp_path / "index.html", '<html lang="  "></html>')
    assert naver.scan_html(tmp_path)["facts"]["langs"] == {}


def test_html_scan_does_not_enter_symlinked_directories(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    write(outside / "x.html", HTML_KO)
    root = tmp_path / "site"
    root.mkdir()
    (root / "linked").symlink_to(outside, target_is_directory=True)
    assert naver.scan_html(root)["facts"]["files_scanned"] == 0


def test_every_naver_finding_tag_is_one_of_the_four_evidence_tags(tmp_path):
    from omnirank.packs.model import EVIDENCE_TAGS
    findings = []
    (tmp_path / "dir.xml").mkdir()
    findings += naver.check_sitemap(tmp_path / "dir.xml")["findings"]         # unreadable
    write(tmp_path / "robots.txt", "User-agent: *\nDisallow: /\n")
    robots = naver.check_robots(tmp_path / "robots.txt")
    findings += robots["findings"]                                            # blocks
    write(tmp_path / "index.html", "<html lang='en'><head></head></html>")
    findings += naver.scan_html(tmp_path)["findings"]                         # no feed, no ko
    empty = tmp_path / "empty"
    empty.mkdir()
    findings += naver.scan_html(empty)["findings"]                            # no html
    findings += naver.readiness(empty)["findings"]
    assert {"naver.sitemap.unreadable", "naver.robots.blocks", "naver.feed.none",
            "naver.ko.none", "naver.html.none"} <= ids(findings)
    for f in findings:
        assert f["evidence"] in EVIDENCE_TAGS, f
    for token in robots["facts"]["tokens"]:
        assert token["evidence"] in EVIDENCE_TAGS and token["token_verified"] is False
