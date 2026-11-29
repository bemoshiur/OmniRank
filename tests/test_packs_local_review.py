"""Review-fix tests for the local task: hostile file types, multi-location refusal, ordered
address matching, hidden-element parity, phone strictness, hours ranges, domain extraction,
standalone Review nodes and proposal warnings."""
from __future__ import annotations

import csv
import io
import json
import os
import signal
import socket

import pytest
from omnirank.cli import main
from omnirank.packs import backlinks as bl
from omnirank.packs import local as lc
from omnirank.packs.entity import run_entity
from omnirank.packs.local import run_local
from omnirank.packs.model import PackError

needs_fifo = pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no mkfifo")


class Timeout(Exception):
    pass


class limit:
    """Fail (instead of hanging the run) when the body takes more than `secs`."""

    def __init__(self, secs=5):
        self.secs = secs

    def __enter__(self):
        def boom(*_):
            raise Timeout("blocked")
        self.old = signal.signal(signal.SIGALRM, boom)
        signal.alarm(self.secs)

    def __exit__(self, *exc):
        signal.alarm(0)
        signal.signal(signal.SIGALRM, self.old)


def make(tmp_path, files):
    for rel, text in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return tmp_path


def lb(ld, body="", footer="", title="Acme"):
    return (f"<html><head><title>{title}</title><script type=\"application/ld+json\">"
            f"{json.dumps(ld)}</script></head><body><h1>{title}</h1>{body}"
            f"<footer>{footer}</footer></body></html>")


def node(name="Acme", phone=None, street=None, postal=None, city="Dhaka", type_="LocalBusiness"):
    n = {"@context": "https://schema.org", "@type": type_, "name": name}
    if phone:
        n["telephone"] = phone
    if street:
        n["address"] = {"@type": "PostalAddress", "streetAddress": street,
                        "addressLocality": city, "postalCode": postal}
    return n


def ids(rep, id_):
    return [f for f in rep.findings if f.id == id_]


# --- (1) FIFOs, devices, size caps ------------------------------------------------------------------


@needs_fifo
def test_backlinks_refuses_a_fifo(tmp_path):
    fifo = tmp_path / "links.csv"
    os.mkfifo(fifo)
    with limit(), pytest.raises(PackError) as e:
        bl.import_links(fifo)
    assert "regular file" in str(e.value)


@pytest.mark.skipif(not os.path.exists("/dev/zero"), reason="no /dev/zero")
def test_backlinks_refuses_a_device():
    with limit(), pytest.raises(PackError) as e:
        bl.import_links("/dev/zero")
    assert "regular file" in str(e.value)


def test_backlinks_size_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(bl, "MAX_CSV_BYTES", 100)
    p = tmp_path / "big.csv"
    p.write_text("source,target\n" + "https://a.com/x,https://b.org/\n" * 20)
    with pytest.raises(PackError) as e:
        bl.import_links(p)
    assert "larger than" in str(e.value)


@needs_fifo
def test_sitescan_skips_a_fifo(tmp_path):
    os.mkfifo(tmp_path / "evil.html")
    make(tmp_path, {"index.html": "<html><head><title>Acme</title></head><body>x</body></html>"})
    with limit():
        rep = run_entity(tmp_path)
    assert any("evil.html" in n and "regular file" in n for n in rep.notes)


@needs_fifo
def test_sitescan_skips_a_fifo_config(tmp_path):
    os.mkfifo(tmp_path / "omnirank.config.json")
    with limit():
        rep = run_local(tmp_path)
    assert any("omnirank.config.json" in n for n in rep.notes)


def test_html_size_cap_is_checked_on_the_open_file(tmp_path, monkeypatch):
    from omnirank.packs import sitescan
    monkeypatch.setattr(sitescan, "MAX_FILE_BYTES", 50)
    make(tmp_path, {"index.html": "<html><body>" + "x" * 500 + "</body></html>"})
    assert any("larger than" in n for n in run_entity(tmp_path).notes)


def test_unix_socket_is_skipped(tmp_path):
    s = socket.socket(socket.AF_UNIX)
    try:
        s.bind(str(tmp_path / "s.html"))
    except OSError:
        pytest.skip("cannot bind a unix socket here")
    with limit():
        run_entity(tmp_path)
    s.close()


# --- (2) multi-location -------------------------------------------------------------------------------

HEAD_CFG = json.dumps({"site": {"name": "Acme", "url": "https://acme.example",
                                "entityType": "LocalBusiness"},
                       "nap": {"street": "12 Road 5", "city": "Dhaka", "postalCode": "1205",
                               "phone": "+880 1712-345678"}})


def test_config_plus_branch_markup_is_refused_not_merged(tmp_path):
    branch = node(phone="+880 1999-111111", street="88 Lake Road", postal="1212")
    site = make(tmp_path, {"omnirank.config.json": HEAD_CFG, "branch.html": lb(branch)})
    rep = run_local(site)
    assert rep.schema["proposal"] is None
    (f,) = ids(rep, "local.multi-location")
    assert "2 entities" in f.message and "+880 1999-111111" in f.message
    assert "+880 1712-345678" in f.message and f.severity == "warning"
    assert rep.schema["entities"] and len(rep.schema["entities"]) == 2


def test_two_branches_without_config_are_refused(tmp_path):
    site = make(tmp_path, {
        "a.html": lb(node(phone="+1 555 111 2222", street="1 Main St", postal="62701")),
        "b.html": lb(node(phone="+1 555 333 4444", street="9 Oak Ave", postal="62704"))})
    rep = run_local(site)
    assert rep.schema["proposal"] is None
    (f,) = ids(rep, "local.multi-location")
    assert "a.html" in f.message and "b.html" in f.message


def test_config_gap_is_not_filled_from_a_conflicting_branch(tmp_path):
    cfg = json.dumps({"site": {"name": "Acme", "url": "https://acme.example",
                               "entityType": "LocalBusiness"},
                      "nap": {"street": "12 Road 5", "postalCode": "1205"}})
    site = make(tmp_path, {"omnirank.config.json": cfg, "b.html": lb(
        node(phone="+1 555 333 4444", street="9 Oak Ave", postal="62704"))})
    rep = run_local(site)
    assert rep.schema["proposal"] is None and ids(rep, "local.multi-location")


def test_same_entity_on_several_pages_is_not_multi_location(tmp_path):
    n = node(phone="+1 555 111 2222", street="1 Main St", postal="62701")
    rep = run_local(make(tmp_path, {"a.html": lb(n), "b.html": lb(n)}))
    assert not ids(rep, "local.multi-location")
    assert rep.schema["proposal"] is not None


# --- (3) address matching is ordered ----------------------------------------------------------------

REF = {"streetAddress": "12 Road 5", "addressLocality": "Dhaka", "postalCode": "1205",
       "text": "12 Road 5, Dhaka, 1205"}


@pytest.mark.parametrize("text,status", [
    ("12 Road 5, Dhaka 1205", "match"),
    ("১২ Rd. ৫, Dhaka ১২০৫", "match"),
    ("Floor 3, 12 Road 5, Dhaka 1205, Bangladesh", "match"),
    ("House 5, Road 12, Dhaka 1205", "mismatch"),          # same bag of tokens, other street
    ("5 Road 12, Dhaka 1205", "mismatch"),
    ("12 Road 5, Dhaka", "incomplete"),                    # no postal code at all
    ("12 Road 5, Dhaka 1209", "mismatch"),                 # different postal code
    ("House 12, Road 7, Dhanmondi, Dhaka 1209", "mismatch"),
])
def test_address_status(text, status):
    assert lc.address_status(REF, text) == status


def test_free_text_addresses_compare_as_sequences():
    ref = {"text": "9 Main St, Springfield 62701"}
    assert lc.address_status(ref, "9 Main Street Springfield 62701") == "match"
    assert lc.address_status(ref, "62701 Springfield Street Main 9") == "mismatch"


def test_incomplete_address_is_advice_not_a_warning(tmp_path):
    site = make(tmp_path, {"omnirank.config.json": HEAD_CFG, "contact.html":
                           "<html><head><title>c</title></head><body>"
                           "<address>12 Road 5, Dhaka</address></body></html>"})
    rep = run_local(site)
    assert not ids(rep, "local.nap.address-inconsistent")
    (f,) = ids(rep, "local.nap.address-incomplete")
    assert f.severity == "advice"
    assert "contact.html (address element)" in rep.nap["address"]["incomplete"]


def test_swapped_house_and_road_is_flagged(tmp_path):
    site = make(tmp_path, {"omnirank.config.json": HEAD_CFG, "contact.html":
                           "<html><head><title>c</title></head><body>"
                           "<address>House 5, Road 12, Dhaka 1205</address></body></html>"})
    assert ids(run_local(site), "local.nap.address-inconsistent")


# --- M1 hidden parity -----------------------------------------------------------------------------------


@pytest.mark.parametrize("attrs", [
    'style="opacity:0"', 'style="font-size:0"', 'style="font-size: 0px"',
    'style="position:absolute;left:-9999px"', 'style="text-indent:-9999px"',
    'style="clip:rect(0,0,0,0)"', 'style="clip-path:inset(50%)"',
    'class="sr-only"', 'class="visually-hidden"', 'class="screen-reader-text"',
    "hidden", 'aria-hidden="true"', 'style="display:none"', 'style="visibility:hidden"'])
def test_hidden_tel_link_is_not_nap(tmp_path, attrs):
    site = make(tmp_path, {"index.html": f"<html><head><title>x</title></head><body>"
                           f"<a href=\"tel:+15559998888\" {attrs}>call</a></body></html>"})
    rep = run_local(site)
    assert "phone" not in rep.nap


def test_hidden_phone_does_not_become_the_proposal_phone(tmp_path):
    n = node(street="1 Main St", postal="62701")
    site = make(tmp_path, {"index.html": lb(n, body='<a href="tel:+15559998888" '
                                              'class="sr-only">x</a>')})
    p = run_local(site).schema["proposal"]
    assert "telephone" not in p["jsonld"]["@graph"][0]


def test_hidden_profile_links_in_entity(tmp_path):
    body = '<a href="https://github.com/acme" style="font-size:0">x</a>'
    page = (f"<html><head><title>Acme</title></head><body><h1>Acme</h1>{body}</body></html>")
    assert run_entity(make(tmp_path, {"index.html": page})).profiles == []


# --- M2 phones ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("text,expected", [
    ("Reg no 12345678901234 Company", []),
    ("Reg 0123456789012", []),
    ("VAT 9876543210", []),
    ("Call 555-123-4567", ["555-123-4567"]),
    ("Tel +8801712345678", ["+8801712345678"]),
    ("Tel 0171 2345678", ["0171 2345678"]),
    ("Founded 2020-2026", []),
])
def test_find_phones_needs_structure(text, expected):
    assert lc.find_phones(text) == expected


@pytest.mark.parametrize("a,b,same", [
    ("+1 1234567", "1234567", False),
    ("+99 1234567", "1234567", False),
    ("+880 1712345678", "1712345678", True),
    ("+123456789012345", "6789012345", False),
])
def test_phone_match_is_not_a_bare_suffix(a, b, same):
    assert lc.phones_match(a, b) is same


# --- M3 hours --------------------------------------------------------------------------------------------


def test_weekday_ranges_may_wrap():
    assert [d for d, _o, _c in lc.parse_hours("Sa-Th 09:00-17:00")] == [
        "Sa", "Su", "Mo", "Tu", "We", "Th"]
    assert [d for d, _o, _c in lc.parse_hours("Fr-Mo 09:00-17:00")] == ["Fr", "Sa", "Su", "Mo"]


@pytest.mark.parametrize("text", ["Mo 24:00-24:00", "Mo 00:00-00:00", "Mo 09:00-09:00",
                                  "শনি-বৃহস্পতি 09:00-17:00"])
def test_ambiguous_or_unsupported_hours_are_rejected(text):
    assert lc.parse_hours(text) is None


def test_bengali_weekdays_are_reported_unparsed(tmp_path):
    cfg = json.dumps({"site": {"name": "A", "url": "https://a.example",
                               "entityType": "LocalBusiness"},
                      "nap": {"phone": "+8801712345678",
                              "openingHours": ["শনি-বৃহস্পতি 09:00-17:00"]}})
    rep = run_local(make(tmp_path, {"omnirank.config.json": cfg}))
    assert ids(rep, "local.hours.unparsed")


# --- M4 domains --------------------------------------------------------------------------------------------


def test_non_http_schemes_are_skipped_not_domains(tmp_path):
    p = tmp_path / "s.csv"
    p.write_text("source,target\njavascript:alert(1),https://b.org/\n"
                 "data:text/html;base64,AAAA,https://b.org/\nmailto:a@b.com,https://b.org/\n"
                 "https://ok.com/a,https://b.org/\n")
    s = bl.summarise(bl.import_links(p))
    assert s["skippedScheme"] == 3 and s["badRows"] == 0
    assert s["referringDomains"]["count"] == 1


def test_idn_and_punycode_are_one_domain(tmp_path):
    uni = "উদাহরণ.বাংলা"
    pun = uni.encode("idna").decode()
    p = tmp_path / "i.csv"
    p.write_text(f"source,target\nhttps://{uni}/a,https://b.org/\nhttps://{pun}/b,https://b.org/\n",
                 encoding="utf-8")
    s = bl.summarise(bl.import_links(p))
    assert s["referringDomains"]["count"] == 1
    assert s["referringDomains"]["top"][0]["domain"] == uni


@pytest.mark.parametrize("host,expected", [
    ("a.b.pe.kr", "b.pe.kr"), ("x.co.id", "x.co.id"), ("shop.com.au", "shop.com.au"),
    ("x.web.id", "x.web.id"), ("www.info.me", "info.me"), ("x.blogspot.com", "x.blogspot.com"),
    ("a.github.io", "a.github.io"), ("www.example.com", "example.com"),
    ("a.b.or.kr", "b.or.kr"), ("deep.x.ne.kr", "x.ne.kr"),
])
def test_registrable_domain_suffixes(host, expected):
    assert bl.registrable_domain(host) == expected


# --- M5 csv ---------------------------------------------------------------------------------------------------


def test_outreach_csv_neutralises_a_domain_that_looks_like_a_formula(tmp_path):
    p = tmp_path / "e.csv"
    p.write_text("source,target\nhttps://-evil.com/x,https://b.org/\n")
    site = make(tmp_path / "site", {"index.html": "<html><head><title>a</title></head></html>"})
    rows = list(csv.reader(io.StringIO(run_entity(site, backlinks=str(p)).outreach_csv())))
    assert rows[1][2] == "'-evil.com"


def test_dead_csv_helper_is_gone_and_anchors_csv_is_wired(capsys):
    assert not hasattr(bl, "domains_csv")
    fixture = os.path.join(os.path.dirname(__file__), "fixtures", "packs", "backlinks",
                           "gsc-anchors.csv")
    assert main(["backlinks", "import", fixture, "--anchors-csv"]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0] == "anchor,class,links,share,heuristic_flag"
    assert "'=hyperlink" in out


# --- M6 standalone Review nodes ----------------------------------------------------------------------------------


def test_standalone_review_of_the_business_is_self_serving(tmp_path):
    rv = {"@context": "https://schema.org", "@type": "Review",
          "itemReviewed": {"@type": "LocalBusiness", "name": "Acme"},
          "author": {"@type": "Person", "name": "Zed Zeta"},
          "reviewRating": {"@type": "Rating", "ratingValue": 5}, "reviewBody": "Great"}
    rep = run_local(make(tmp_path, {"index.html": lb(rv)}))
    assert ids(rep, "local.review.self-serving")
    assert ids(rep, "local.review.not-visible")


def test_standalone_review_of_something_else_is_not_flagged(tmp_path):
    rv = {"@context": "https://schema.org", "@type": "Review",
          "itemReviewed": {"@type": "Book", "name": "A Book"},
          "author": {"@type": "Person", "name": "Zed Zeta"},
          "reviewRating": {"@type": "Rating", "ratingValue": 5}}
    rep = run_local(make(tmp_path, {"index.html": lb(rv, body="<p>Zed Zeta 5</p>")}))
    assert not ids(rep, "local.review.self-serving")


# --- M7 proposal warnings --------------------------------------------------------------------------------------------


def test_proposal_warns_when_markup_conflicts_with_visible_nap(tmp_path):
    n = node(phone="+1 555 111 2222", street="1 Main St", postal="62701", city="Springfield")
    site = make(tmp_path, {"index.html": lb(n),
                           "contact.html": "<html><head><title>c</title></head><body>"
                                           "<address>77 Elm Street, Springfield 62701</address>"
                                           "</body></html>"})
    rep = run_local(site)
    warnings = rep.schema["proposal"]["warnings"]
    assert warnings and "address" in warnings[0]
    assert "WARNING" in rep.to_text()


def test_clean_proposal_has_no_warnings(tmp_path):
    n = node(phone="+1 555 111 2222", street="1 Main St", postal="62701", city="Springfield")
    rep = run_local(make(tmp_path, {"index.html": lb(n)}))
    assert rep.schema["proposal"]["warnings"] == []
