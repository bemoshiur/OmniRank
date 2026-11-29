"""`omnirank pack local` (spec B13): NAP consistency, LocalBusiness markup from real NAP data,
hours, review-markup safety and the manual Google Business Profile checklist.

Fixture: tests/fixtures/packs/local. Hand-computed from those files:

* phone: config, the Bengali-digit footer on index.html, the tel: link and the JSON-LD on
  contact.html are all 01712 345678 (4 sources); about.html's footer says +880 1799-999999;
* name: contact.html's footer copyright says "Dhaka Dental Clinic", everything else "Care";
* address: config, contact.html's <address> and its JSON-LD agree; about.html says Road 7 / 1209;
* hours: config has Mo-Fr 09:00-17:00 and Sa 10:00-14:00, contact.html's markup only Mon-Fri;
* services.html marks up aggregateRating 4.9 / 120 reviews that the page never shows.
"""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest
from omnirank.cli import main
from omnirank.packs import local as lc
from omnirank.packs.local import run_local
from omnirank.packs.model import PackError, has_findings
from omnirank.schema.validate import validate

FIX = Path(__file__).parent / "fixtures" / "packs" / "local"


@pytest.fixture(scope="module")
def rep():
    return run_local(FIX)


def ids(rep, id_):
    return [f for f in rep.findings if f.id == id_]


def make(tmp_path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return tmp_path


def lb_page(ld: dict, body="", footer="", title="Acme"):
    return (f"<html><head><title>{title}</title><script type=\"application/ld+json\">"
            f"{json.dumps(ld)}</script></head><body><h1>{title}</h1>{body}"
            f"<footer>{footer}</footer></body></html>")


# --- normalisation units -------------------------------------------------------------------------


@pytest.mark.parametrize("a,b,same", [
    ("+880 1712-345678", "01712345678", True),
    ("+880 1712-345678", "০১৭১২-৩৪৫৬৭৮", True),                    # Bengali digits
    ("+88-01712-345678", "+8801712345678", True),
    ("+44 (0)20 7946 0000", "020 7946 0000", True),
    ("(555) 123-4567 ext. 12", "555.123.4567", True),
    ("+1 555 123 4567", "555-123-4567", True),
    ("+880 1712-345678", "+880 1799-999999", False),
    ("01712345678", "01712345679", False),
    ("12345", "12345", True),
    ("+44 20 7946 0000", "+1 20 7946 0000", False),
    ("123456", "+99123456", False),                                # too short to suffix-match
])
def test_phone_matching(a, b, same):
    assert lc.phones_match(a, b) is same


@pytest.mark.parametrize("text,expected", [
    ("Mo-Fr 09:00-17:00", [(d, "09:00", "17:00") for d in ("Mo", "Tu", "We", "Th", "Fr")]),
    ("Sa 10:00-14:00", [("Sa", "10:00", "14:00")]),
    ("Mo,We,Fr 8:30-12:00", [("Mo", "08:30", "12:00"), ("We", "08:30", "12:00"),
                             ("Fr", "08:30", "12:00")]),
    ("Su 00:00-24:00", [("Su", "00:00", "24:00")]),
    ("daily 9ish", None), ("Mo-Fr 25:00-17:00", None), ("Fr-Mo 09:00-17:00", None),
    ("", None),
])
def test_parse_hours(text, expected):
    assert lc.parse_hours(text) == expected


def test_digit_normalisation_and_abbreviations():
    assert lc.norm_address_tokens("১২ Rd. ৫, Dhaka ১২০৫") == ["12", "road", "5", "dhaka", "1205"]
    assert lc.norm_address_tokens("Suite 4, 9 Main St") == ["suite", "4", "9", "main", "street"]


# --- the fixture site, hand computed ---------------------------------------------------------------


def test_phone_clusters(rep):
    phone = rep.nap["phone"]
    assert phone["reference"] == "+880 1712-345678"
    assert sorted(phone["consistent"]) == ["config:nap.phone", "contact.html (schema)",
                                           "contact.html (tel link)", "index.html (footer)"]
    assert len(phone["variants"]) == 1
    assert phone["variants"][0]["value"] == "+880 1799-999999"
    assert phone["variants"][0]["sources"] == ["about.html (footer)"]
    (f,) = ids(rep, "local.nap.phone-inconsistent")
    assert f.severity == "warning" and f.path == "about.html" and f.evidence == "[correlational]"


def test_bengali_footer_phone_counts_as_the_same_number(rep):
    first = rep.nap["phone"]["consistent"]
    assert any(s.startswith("index.html") for s in first)
    assert "config:nap.phone" in first


def test_name_variant(rep):
    (f,) = ids(rep, "local.nap.name-inconsistent")
    assert "Dhaka Dental Clinic" in f.message and f.path == "contact.html"


def test_address_variant(rep):
    (f,) = ids(rep, "local.nap.address-inconsistent")
    assert f.path == "about.html" and "House 12" in f.message
    ok = rep.nap["address"]["consistent"]
    assert "contact.html (address element)" in ok and "contact.html (schema)" in ok


def test_hours_mismatch_between_config_and_markup(rep):
    (f,) = ids(rep, "local.hours.mismatch")
    assert f.severity == "warning" and f.path == "contact.html"
    assert "Sa 10:00-14:00" in f.message
    assert not ids(rep, "local.hours.not-visible")      # 9:00 AM / 5:00 PM are on the page
    assert len(rep.hours["config"]) == 6


def test_self_serving_review_markup_is_flagged(rep):
    (s,) = ids(rep, "local.review.self-serving")
    assert s.path == "services.html" and s.severity == "warning"
    assert s.evidence == "[guideline]"
    (v,) = ids(rep, "local.review.not-visible")
    assert v.severity == "error" and "4.9" in v.message and "120" in v.message


def test_proposal_is_built_only_from_real_nap_data(rep):
    p = rep.schema["proposal"]
    assert p["type"] == "LocalBusiness"
    node = p["jsonld"]["@graph"][0]
    assert node["name"] == "Dhaka Dental Care"
    assert node["telephone"] == "+880 1712-345678"
    assert node["email"] == "hello@dhakadental.example"
    assert node["address"] == {"@type": "PostalAddress", "streetAddress": "12 Road 5",
                               "addressLocality": "Dhaka", "addressRegion": "Dhaka Division",
                               "postalCode": "1205", "addressCountry": "BD"}
    assert node["geo"] == {"@type": "GeoCoordinates", "latitude": 23.7465, "longitude": 90.376}
    specs = node["openingHoursSpecification"]
    assert [(s["dayOfWeek"], s["opens"], s["closes"]) for s in specs] == [
        ([f"https://schema.org/{d}" for d in
          ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")], "09:00", "17:00"),
        ("https://schema.org/Saturday", "10:00", "14:00")]
    assert node["description"].startswith("Family dentist in Dhanmondi")
    assert "aggregateRating" not in node and "review" not in node
    assert p["sources"]["LocalBusiness.telephone"] == "config:nap.phone"
    assert p["validation"]["valid"] is True
    assert validate(p["jsonld"]).is_valid


def test_proposal_never_invents_missing_fields(rep):
    node = rep.schema["proposal"]["jsonld"]["@graph"][0]
    for key in ("image", "priceRange", "servesCuisine", "menu", "sameAs"):
        assert key not in node


def test_existing_markup_is_reported(rep):
    pages = {e["page"]: e["types"] for e in rep.schema["existing"]}
    assert pages == {"contact.html": ["Dentist"], "services.html": ["Dentist"]}


def test_gbp_checklist_is_manual(rep):
    assert len(rep.checklist) >= 8
    assert all(c["manual"] and not c["checked"] and c["evidence"] for c in rep.checklist)
    assert any("Google Business Profile" in c["label"] or "profile" in c["label"].lower()
               for c in rep.checklist)
    assert all("UNVERIFIED" in c["checkedOn"] for c in rep.checklist if c["source"])


def test_exit_status_reflects_warnings(rep):
    assert has_findings(rep.findings)


def test_json_has_no_scores(rep):
    d = rep.to_dict()
    assert d["writes"] is False and d["network"] is False
    assert "score" not in json.dumps(d).lower()


# --- other sites -------------------------------------------------------------------------------------


def test_empty_site_has_no_nap_and_no_proposal(tmp_path):
    rep = run_local(tmp_path)
    assert [f.id for f in rep.findings] == ["local.nap.none"]
    assert rep.schema["proposal"] is None
    assert not has_findings(rep.findings)


def test_missing_root_is_an_error(tmp_path):
    with pytest.raises(PackError):
        run_local(tmp_path / "nope")


def test_consistent_site_is_clean_and_uses_page_markup_when_no_config(tmp_path):
    ld = {"@context": "https://schema.org", "@type": "Plumber", "name": "Acme Plumbing",
          "telephone": "+1 555 123 4567",
          "address": {"@type": "PostalAddress", "streetAddress": "9 Main St",
                      "addressLocality": "Springfield", "postalCode": "62701"},
          "aggregateRating": {"@type": "AggregateRating", "ratingValue": 5, "reviewCount": 9}}
    site = make(tmp_path, {
        "index.html": lb_page(ld, title="Acme Plumbing", footer="&copy; 2026 Acme Plumbing. "
                              "Call (555) 123-4567"),
        "contact.html": "<html><head><title>Contact</title></head><body><address>9 Main Street, "
                        "Springfield 62701</address><a href=\"tel:5551234567\">call</a>"
                        "</body></html>"})
    rep = run_local(site)
    assert not ids(rep, "local.nap.phone-inconsistent")
    assert not ids(rep, "local.nap.address-inconsistent")
    assert not ids(rep, "local.nap.name-inconsistent")
    p = rep.schema["proposal"]
    node = p["jsonld"]["@graph"][0]
    assert node["telephone"] == "+1 555 123 4567"
    assert p["sources"]["LocalBusiness.telephone"].startswith("input:jsonld:index.html")
    assert "aggregateRating" not in node           # never carried over from the page


def test_visible_reviews_still_never_emitted_but_not_called_invisible(tmp_path):
    ld = {"@context": "https://schema.org", "@type": "LocalBusiness", "name": "Acme",
          "telephone": "+1 555 123 4567",
          "aggregateRating": {"@type": "AggregateRating", "ratingValue": 4.5,
                              "reviewCount": 12}}
    site = make(tmp_path, {"index.html": lb_page(ld, body="<p>Rated 4.5 from 12 reviews.</p>")})
    rep = run_local(site)
    assert ids(rep, "local.review.self-serving")
    assert not ids(rep, "local.review.not-visible")
    assert "aggregateRating" not in rep.schema["proposal"]["jsonld"]["@graph"][0]


def test_rating_out_of_range_is_an_error(tmp_path):
    ld = {"@context": "https://schema.org", "@type": "LocalBusiness", "name": "Acme",
          "aggregateRating": {"@type": "AggregateRating", "ratingValue": 9, "reviewCount": 3}}
    rep = run_local(make(tmp_path, {"index.html": lb_page(ld, body="9 3")}))
    assert ids(rep, "local.review.rating-range")


def test_individual_review_without_visible_author(tmp_path):
    ld = {"@context": "https://schema.org", "@type": "LocalBusiness", "name": "Acme",
          "review": [{"@type": "Review", "author": {"@type": "Person", "name": "Zed Zeta"},
                      "reviewRating": {"@type": "Rating", "ratingValue": 5},
                      "reviewBody": "Lovely"}]}
    rep = run_local(make(tmp_path, {"index.html": lb_page(ld, body="<p>Welcome</p>")}))
    assert ids(rep, "local.review.self-serving")
    assert ids(rep, "local.review.not-visible")


def test_hours_unparsed_and_not_visible(tmp_path):
    ld = {"@context": "https://schema.org", "@type": "LocalBusiness", "name": "Acme",
          "openingHours": ["Mo-Fr 09:00-17:00", "weekends by chance"]}
    rep = run_local(make(tmp_path, {"index.html": lb_page(ld, body="<p>Come by.</p>")}))
    assert ids(rep, "local.hours.unparsed")
    assert ids(rep, "local.hours.not-visible")


def test_invalid_existing_markup_is_one_finding_per_page(tmp_path):
    ld = {"@context": "https://schema.org", "@type": "LocalBusiness", "name": "A",
          "address": "9 Main St",
          "openingHoursSpecification": [{"@type": "OpeningHoursSpecification",
                                         "dayOfWeek": "Monday", "opens": "9am", "closes": "x"}]}
    rep = run_local(make(tmp_path, {"index.html": lb_page(ld)}))
    (f,) = ids(rep, "local.schema.invalid")
    assert f.evidence == "[standard]" and f.path == "index.html"


def test_required_property_missing_from_existing_markup(tmp_path):
    ld = {"@context": "https://schema.org", "@type": "LocalBusiness", "telephone": "+1 555 123 4567"}
    rep = run_local(make(tmp_path, {"index.html": lb_page(ld)}))
    (f,) = ids(rep, "local.schema.required-missing")
    assert "name" in f.message and "address" in f.message and f.severity == "advice"


def test_no_hours_anywhere(tmp_path):
    ld = {"@context": "https://schema.org", "@type": "LocalBusiness", "name": "Acme",
          "telephone": "+1 555 123 4567"}
    rep = run_local(make(tmp_path, {"index.html": lb_page(ld)}))
    assert ids(rep, "local.hours.none")


def test_nap_without_localbusiness_markup(tmp_path):
    site = make(tmp_path, {"index.html": "<html><head><title>x</title></head><body>"
                           "<footer><address>9 Main St, Springfield 62701</address>"
                           "<a href=\"tel:+15551234567\">x</a></footer></body></html>"})
    rep = run_local(site)
    assert ids(rep, "local.schema.missing")


def test_abbreviated_address_is_not_a_variant(tmp_path):
    cfg = json.dumps({"site": {"name": "Acme", "url": "https://acme.example",
                               "entityType": "LocalBusiness"},
                      "nap": {"street": "12 Road 5", "city": "Dhaka", "postalCode": "1205",
                              "phone": "+8801712345678"}})
    site = make(tmp_path, {"omnirank.config.json": cfg, "index.html":
                           "<html><head><title>Acme</title></head><body><address>১২ Rd. ৫, "
                           "Dhaka ১২০৫</address></body></html>"})
    assert not ids(run_local(site), "local.nap.address-inconsistent")


def test_hostile_inputs(tmp_path):
    (tmp_path / "omnirank.config.json").write_text("{not json")
    (tmp_path / "a.html").write_text(lb_page({"@type": "LocalBusiness", "name": "A"}) * 1)
    (tmp_path / "nul.html").write_bytes(b"<html>\x00<title>t")
    outside = tmp_path.parent / (tmp_path.name + "-secret.html")
    outside.write_text(lb_page({"@type": "LocalBusiness", "name": "Outside Secret",
                                "telephone": "+1 999 999 9999"}))
    os.symlink(outside, tmp_path / "evil.html")
    rep = run_local(tmp_path)
    assert "Outside Secret" not in json.dumps(rep.to_dict())
    assert any("omnirank.config.json" in n for n in rep.notes)


def test_terminal_text_is_sanitised(tmp_path):
    ld = {"@type": "LocalBusiness", "name": "Acme\x1b[31m\u202e", "telephone": "+1 555 123 4567"}
    site = make(tmp_path, {"index.html": lb_page(ld), "b.html": lb_page(
        {"@type": "LocalBusiness", "name": "Other\x07 Name"})})
    text = run_local(site).to_text()
    assert "\x1b" not in text and "\u202e" not in text and "\x07" not in text


def test_does_not_modify_the_site(tmp_path):
    dst = tmp_path / "copy"
    shutil.copytree(FIX, dst)
    before = {p.name: p.read_bytes() for p in dst.iterdir()}
    run_local(dst)
    assert {p.name: p.read_bytes() for p in dst.iterdir()} == before


# --- CLI ----------------------------------------------------------------------------------------


def test_cli_json(capsys):
    assert main(["pack", "local", "--root", str(FIX), "--json"]) == 1
    data = json.loads(capsys.readouterr().out)
    assert {f["id"] for f in data["findings"]} >= {
        "local.nap.phone-inconsistent", "local.review.self-serving"}
    assert data["schema"]["proposal"]["type"] == "LocalBusiness"


def test_cli_text(capsys):
    main(["pack", "local", "--root", str(FIX)])
    out = capsys.readouterr().out
    assert "MANUAL" in out and "Google Business Profile" in out
    assert "application/ld+json" in out and "never" in out.lower()
    assert "\x1b" not in out


def test_cli_bad_root(capsys, tmp_path):
    assert main(["pack", "local", "--root", str(tmp_path / "nope")]) == 2
    assert "omnirank:" in capsys.readouterr().err
