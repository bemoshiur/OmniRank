"""Review round 1 for Yandex/Naver: provenance wording, UTF-16/32 DOCTYPE, bounded memory,
control characters in server text, report-only robots finding, dropped Yandex hosts,
confined paths, neutral URL validators."""
import inspect
import json
import re
import subprocess
import sys
import textwrap
from pathlib import Path

import httpx
import pytest
import respx
from omnirank.cli import main
from omnirank.connect import http as http_mod
from omnirank.connect import naver, secrets, urlcheck, yandex
from omnirank.connect.constants import YANDEX_BASE
from omnirank.connect.http import ApiClient, ApiError

ROOT = Path(__file__).resolve().parents[1]
SM_NS = "http://www.sitemaps.org/schemas/sitemap/0.9"
CTL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
TOKEN = "y0_AgAAAAAexampleTokenValue1234567890abcdef"
UID, HID = 4242, "https:example.com:443"


@pytest.fixture(autouse=True)
def rx():
    secrets.forget_secrets()
    with respx.mock(assert_all_called=False) as router:
        yield router
    secrets.forget_secrets()


def write(path, text, enc="utf-8"):
    path.write_bytes(text.encode(enc))
    return path


def ids(findings):
    return {f["id"] for f in findings}


def urlset(n):
    return (f'<?xml version="1.0"?><urlset xmlns="{SM_NS}">'
            + "".join(f"<url><loc>https://a.com/{i}</loc></url>" for i in range(n))
            + "</urlset>")


# --- 1. provenance of the crawler tokens --------------------------------------------------------

def test_no_file_claims_the_spec_names_the_naver_tokens():
    for rel in ("scripts/py/omnirank/connect/constants.py",
                "scripts/py/omnirank/connect/naver.py", "docs/connect/naver.md",
                "CHANGELOG.md", "README.md", "ROADMAP.md"):
        text = (ROOT / rel).read_text(encoding="utf-8")
        for m in re.finditer(r"spec(?:'s)? names?", text, re.IGNORECASE):
            window = text[max(0, m.start() - 200): m.end() + 200]
            assert "Yeti" not in window and "NaverBot" not in window, rel


def test_checklist_says_where_the_tokens_come_from():
    text = naver.format_checklist(naver.checklist(None))
    assert "third-party" in text and "UNVERIFIED" in text
    assert "the spec's names" not in text


def test_token_facts_and_blocking_finding_are_marked_unverified(tmp_path):
    write(tmp_path / "robots.txt", "User-agent: Yeti\nDisallow: /\n")
    res = naver.check_robots(tmp_path / "robots.txt")
    for t in res["facts"]["tokens"]:
        assert t["evidence"] == "[experimental]" and t["token_verified"] is False
    f = next(f for f in res["findings"] if f["id"] == "naver.robots.blocks")
    assert f["evidence"] == "[experimental]" and "UNVERIFIED" in f["message"]


def test_cli_text_and_json_mark_every_token_line(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    write(tmp_path / "robots.txt", "User-agent: *\nAllow: /\n")
    assert main(["connect", "naver", "check"]) in (0, 1)
    out = capsys.readouterr().out
    lines = [x for x in out.splitlines() if "robots.txt for" in x]
    assert len(lines) == 2 and all("[experimental] (UNVERIFIED token)" in x for x in lines)
    main(["connect", "naver", "check", "--json"])
    data = json.loads(capsys.readouterr().out)
    assert all(t["evidence"] == "[experimental]" and t["token_verified"] is False
               for t in data["facts"]["robots"]["tokens"])


def test_constants_cite_third_party_sources_and_unverified():
    src = (ROOT / "scripts/py/omnirank/connect/constants.py").read_text()
    i = src.index("NAVER_CRAWLER_TOKENS")
    block = src[max(0, i - 900): i + 100]
    assert "UNVERIFIED" in block and "third-party" in block


# --- 2. DOCTYPE / entities through other encodings; parser flags --------------------------------

DOCTYPE = '<!DOCTYPE x [<!ENTITY e "boom">]>'


@pytest.mark.parametrize("enc,bom", [("utf-16-le", True), ("utf-16-be", True),
                                     ("utf-16-le", False), ("utf-16-be", False)])
def test_utf16_doctype_is_refused(tmp_path, enc, bom):
    xml = f'<?xml version="1.0"?>{DOCTYPE}<urlset xmlns="{SM_NS}"><url><loc>&e;</loc></url></urlset>'
    data = xml.encode(enc)
    if bom:
        data = (b"\xff\xfe" if enc.endswith("le") else b"\xfe\xff") + data
    p = tmp_path / "s.xml"
    p.write_bytes(data)
    res = naver.check_sitemap(p)
    assert "naver.sitemap.doctype" in ids(res["findings"]) and res["facts"]["urls"] is None


def test_utf16_external_entity_is_not_read(tmp_path):
    secret = write(tmp_path / "secret.txt", "TOP-SECRET-VALUE")
    xml = (f'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY e SYSTEM "file://{secret}">]>'
           f'<urlset xmlns="{SM_NS}"><url><loc>&e;</loc></url></urlset>')
    p = tmp_path / "s.xml"
    p.write_bytes(b"\xff\xfe" + xml.encode("utf-16-le"))
    assert "TOP-SECRET-VALUE" not in repr(naver.check_sitemap(p))


@pytest.mark.parametrize("data", [b"\xff\xfe\x00\x00<\x00\x00\x00", b"\x00\x00\xfe\xff\x00\x00\x00<",
                                  b"<urlset>\xff\xfe\xfa</urlset>"])
def test_utf32_and_undecodable_are_refused_not_parsed(tmp_path, data):
    p = tmp_path / "s.xml"
    p.write_bytes(data)
    res = naver.check_sitemap(p)
    assert "naver.sitemap.unsupported-encoding" in ids(res["findings"])
    assert res["facts"]["urls"] is None


def test_valid_utf16_sitemap_is_still_counted(tmp_path):
    p = tmp_path / "s.xml"
    p.write_bytes(b"\xff\xfe" + urlset(3).replace("UTF-8", "UTF-16").encode("utf-16-le"))
    assert naver.check_sitemap(p)["facts"]["urls"] == 3


def test_xmlsafe_is_the_shared_implementation():
    src = inspect.getsource(naver)
    assert "xmlsafe" in src and "_DOCTYPE" not in src


def test_lxml_parser_flags_are_passed(tmp_path, monkeypatch):
    seen = {}
    real = naver.etree.iterparse

    def spy(*a, **kw):
        seen.update(kw)
        return real(*a, **kw)
    monkeypatch.setattr(naver.etree, "iterparse", spy)
    write(tmp_path / "s.xml", urlset(1))
    naver.check_sitemap(tmp_path / "s.xml")
    assert seen["resolve_entities"] is False and seen["no_network"] is True
    assert seen["huge_tree"] is False and seen["load_dtd"] is False


def test_deeply_nested_xml_is_an_error_not_a_crash(tmp_path):
    p = write(tmp_path / "s.xml", f'<urlset xmlns="{SM_NS}">' + "<a>" * 5000 + "</a>" * 5000
              + "</urlset>")
    assert "naver.sitemap.invalid-xml" in ids(naver.check_sitemap(p)["findings"])


# --- 3. memory ----------------------------------------------------------------------------------

def test_element_cap_stops_the_parse(tmp_path, monkeypatch):
    monkeypatch.setattr(naver, "MAX_ELEMENTS", 50)
    p = write(tmp_path / "s.xml", f'<urlset xmlns="{SM_NS}">' + "<a/>" * 500 + "</urlset>")
    res = naver.check_sitemap(p)
    assert "naver.sitemap.too-many-elements" in ids(res["findings"])


def test_non_url_elements_are_released_as_they_end(tmp_path, monkeypatch):
    """Elements under the root that are not url/sitemap must not pile up (the root would
    keep every one alive)."""
    kept = {}
    real = naver.etree.iterparse

    def spy(*a, **kw):
        it = real(*a, **kw)
        for ev, el in it:
            yield ev, el
            if el.getparent() is not None and ev == "end":
                kept["max"] = max(kept.get("max", 0), len(el.getparent()))
    monkeypatch.setattr(naver.etree, "iterparse", spy)
    write(tmp_path / "s.xml", f'<urlset xmlns="{SM_NS}">' + "<a/>" * 200_000 + "</urlset>")
    naver.check_sitemap(tmp_path / "s.xml")
    assert kept["max"] < 50_000        # lxml reads in 32 KB chunks; without release: 200,000


def test_hostile_40mb_sitemap_stays_within_a_small_memory_budget(tmp_path):
    p = tmp_path / "s.xml"
    with open(p, "w") as f:
        f.write(f'<urlset xmlns="{SM_NS}">')
        chunk = "<a/>" * 250_000
        f.writelines(chunk for _ in range(40))
        f.write("</urlset>")
    code = textwrap.dedent(f"""
        import resource, sys
        sys.path.insert(0, {str(Path(naver.__file__).parents[2])!r})
        from omnirank.connect import naver
        base = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        res = naver.check_sitemap({str(p)!r})
        grown = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - base
        print(grown if sys.platform == "darwin" else grown * 1024)
    """)
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         timeout=120, check=True)
    assert int(out.stdout.strip()) < 400_000_000


# --- 4. control characters in server text -------------------------------------------------------

@pytest.mark.parametrize("body", [
    {"error": {"status": "X\x1b", "message": "a\x1b[31mb\x07\x85"}},
    {"error": "bad\x1b[0m", "error_description": "d\x1b[0m\x9b"},
    {"error_code": "C\x1b", "error_message": "m\x1b[2J"},
    {"ErrorCode": 5, "Message": "bing\x1b\x08"},
])
def test_error_detail_has_no_control_characters(rx, body):
    rx.get("https://x.example/a").mock(return_value=httpx.Response(400, json=body))
    with pytest.raises(ApiError) as exc:
        ApiClient(None, sleep=lambda s: None).request("GET", "https://x.example/a")
    assert not CTL.search(str(exc.value))


def test_non_json_content_type_has_no_control_characters():
    resp = http_mod._Resp(500, httpx.Headers({"Content-Type": "text/html\x1b[31m"}), b"x")
    assert not CTL.search(http_mod._error_detail(resp))


# --- 5. robots finding is info and does not fail the command ------------------------------------

def test_blocked_token_is_info_and_exit_zero(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    write(tmp_path / "robots.txt", "User-agent: Yeti\nDisallow: /\n")
    write(tmp_path / "sitemap.xml", urlset(1))
    write(tmp_path / "index.html", '<html lang="ko"><head><link rel="alternate" '
                                   'type="application/rss+xml" href="/r.xml"></head></html>')
    code = main(["connect", "naver", "check", "--json"])
    data = json.loads(capsys.readouterr().out)
    f = next(f for f in data["findings"] if f["id"] == "naver.robots.blocks")
    assert f["severity"] == "info" and code == 0


# --- 6. dropped Yandex hosts --------------------------------------------------------------------

def test_hosts_report_counts_dropped_entries(rx):
    rx.get(f"{YANDEX_BASE}/user/{UID}/hosts").mock(return_value=httpx.Response(200, json={
        "hosts": [{"host_id": HID, "ascii_host_url": "x", "verified": True},
                  {"host_id": "https:বাংলা.com:443", "verified": True},
                  {"host_id": "bad", "verified": True}, "junk",
                  {"host_id": HID, "verified": "yes"}]}))
    res = yandex.make_client(TOKEN).hosts_report(UID)
    assert len(res["hosts"]) == 1 and res["dropped"] == 4


def test_cli_hosts_prints_and_json_carries_the_dropped_count(rx, tmp_path, monkeypatch,
                                                             capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OMNIRANK_YANDEX_TOKEN", TOKEN)
    rx.get(f"{YANDEX_BASE}/user/{UID}/hosts").mock(return_value=httpx.Response(200, json={
        "hosts": [{"host_id": HID, "ascii_host_url": "x", "verified": True},
                  {"host_id": "bad", "verified": True}]}))
    assert main(["connect", "yandex", "hosts", "--user-id", str(UID)]) == 0
    assert "1 entr" in capsys.readouterr().out
    main(["connect", "yandex", "hosts", "--user-id", str(UID), "--json"])
    assert json.loads(capsys.readouterr().out)["dropped"] == 1


# --- 7. confined paths --------------------------------------------------------------------------

def test_confine_refuses_paths_outside_the_root(tmp_path):
    root = tmp_path / "site"
    root.mkdir()
    outside = write(tmp_path / "sm.xml", urlset(1))
    with pytest.raises(naver.NaverError, match="outside"):
        naver.readiness(root, sitemap=outside, confine=True)
    with pytest.raises(naver.NaverError, match="outside"):
        naver.readiness(root, robots=tmp_path / ".." / "x.txt", confine=True)
    page = write(tmp_path / "p.html", "<html></html>")
    with pytest.raises(naver.NaverError, match="outside"):
        naver.readiness(root, files=[page], confine=True)


def test_confine_refuses_symlinks_even_inside_the_root(tmp_path):
    root = tmp_path / "site"
    root.mkdir()
    real = write(root / "real.xml", urlset(1))
    (root / "link.xml").symlink_to(real)
    (root / "d").mkdir()
    with pytest.raises(naver.NaverError, match="symlink"):
        naver.readiness(root, sitemap=root / "link.xml", confine=True)
    (root / "dl").symlink_to(root / "d", target_is_directory=True)
    write(root / "d" / "s.xml", urlset(1))
    with pytest.raises(naver.NaverError, match="symlink"):
        naver.readiness(root, sitemap=root / "dl" / "s.xml", confine=True)


def test_confine_accepts_paths_inside_the_root(tmp_path):
    root = tmp_path / "site"
    root.mkdir()
    write(root / "sm.xml", urlset(2))
    res = naver.readiness(root, sitemap=root / "sm.xml", confine=True)
    assert res["facts"]["sitemap"]["urls"] == 2
    assert naver.readiness(root, sitemap="sm.xml".replace("sm", str(root / "sm")),
                           confine=True)["facts"]["sitemap"]["urls"] == 2


def test_default_still_accepts_any_local_path_and_cli_flag_confines(tmp_path, monkeypatch,
                                                                   capsys):
    root = tmp_path / "site"
    root.mkdir()
    other = write(tmp_path / "sm.xml", urlset(1))
    monkeypatch.chdir(root)
    assert main(["connect", "naver", "check", "--sitemap", str(other)]) in (0, 1)
    capsys.readouterr()
    code = main(["connect", "naver", "check", "--sitemap", str(other), "--confine"])
    assert code == 2 and "outside" in capsys.readouterr().err


def test_docs_say_paths_are_unconfined_by_default():
    text = (ROOT / "docs/connect/naver.md").read_text(encoding="utf-8")
    assert "--confine" in text and "MCP" in text


# --- 8. neutral validators; hreflang fact -------------------------------------------------------

def test_naver_does_not_import_yandex():
    assert "yandex" not in inspect.getsource(naver).lower()


def test_urlcheck_site_origin_and_idna():
    assert urlcheck.site_origin("https://Example.com/") == "https://example.com"
    assert urlcheck.idna_host("বাংলা.com").startswith("xn--")
    for bad in ("ftp://x.com", "https://u@x.com", "https://x.com/p", "https://x.com\n", ""):
        with pytest.raises(urlcheck.UrlCheckError):
            urlcheck.site_origin(bad)
    with pytest.raises(urlcheck.UrlCheckError):
        urlcheck.idna_host("a" * 70 + ".com")


def test_yandex_still_raises_its_own_error_type():
    with pytest.raises(yandex.YandexError):
        yandex.validate_host_url("ftp://x.com")


def test_hreflang_ko_fact_reflects_the_sitemap_too(tmp_path):
    write(tmp_path / "index.html", "<html lang='en'></html>")
    write(tmp_path / "sitemap.xml",
          f'<urlset xmlns="{SM_NS}" xmlns:xhtml="http://www.w3.org/1999/xhtml"><url>'
          '<loc>https://a.com/</loc><xhtml:link rel="alternate" hreflang="ko" '
          'href="https://a.com/ko"/></url></urlset>')
    assert naver.readiness(tmp_path)["facts"]["hreflang_ko"] is True
    (tmp_path / "sitemap.xml").unlink()
    assert naver.readiness(tmp_path)["facts"]["hreflang_ko"] is False


def test_hreflang_ko_fact_reflects_the_pages_too(tmp_path):
    write(tmp_path / "index.html", '<html lang="en"><head><link rel="alternate" '
                                   'hreflang="ko-KR" href="https://a.com/ko/"></head></html>')
    assert naver.readiness(tmp_path)["facts"]["hreflang_ko"] is True


def test_checklist_names_third_party_origin_of_the_tokens_exactly_once():
    lines = [x for x in naver.format_checklist(naver.checklist(None)).splitlines()
             if "Crawler tokens to check" in x or "third-party" in x]
    assert lines and all("UNVERIFIED" in " ".join(lines) for _ in lines)


def test_hosts_beyond_the_cap_count_as_dropped(rx, monkeypatch):
    monkeypatch.setattr(yandex, "MAX_HOSTS", 2)
    rx.get(f"{YANDEX_BASE}/user/{UID}/hosts").mock(return_value=httpx.Response(200, json={
        "hosts": [{"host_id": f"https:h{i}.example.com:443", "verified": True}
                  for i in range(5)]}))
    res = yandex.make_client(TOKEN).hosts_report(UID)
    assert len(res["hosts"]) == 2 and res["dropped"] == 3


@pytest.mark.parametrize("decl", ["<!doctype x>", "<!DocType x>", '<!entity e "v">', "<!EnTiTy e 'v'>"])
def test_declaration_check_is_case_insensitive(tmp_path, decl):
    p = write(tmp_path / "s.xml", f'<?xml version="1.0"?>{decl}<urlset xmlns="{SM_NS}"/>')
    assert "naver.sitemap.doctype" in ids(naver.check_sitemap(p)["findings"])


@pytest.mark.parametrize("host", ["exa mple.com", "a_b.com", "x/y.com", "-a.com", "a.com\n"])
def test_idna_host_rejects_non_host_characters(host):
    with pytest.raises(urlcheck.UrlCheckError):
        urlcheck.idna_host(host)
