"""`omnirank pack entity` (spec B9): entity-footprint checklist.

Fixture: tests/fixtures/packs/local (a four-page dental-clinic site plus omnirank.config.json).
Expected values were worked out by hand from those files:

* profile links visible on the site: facebook, linkedin, github, instagram (the facebook
  sharer link and the sr-only link are not profiles);
* schema sameAs on index.html: facebook, linkedin; config sameAs adds x (facebook repeated);
* the contact page footer says "Dhaka Dental Clinic", the other sources say "Dhaka Dental Care".
"""
from __future__ import annotations

import csv
import io
import json
import os
import socket
from pathlib import Path

import pytest
from omnirank.cli import main
from omnirank.packs.entity import run_entity
from omnirank.packs.model import PackError, has_findings

FIX = Path(__file__).parent / "fixtures" / "packs" / "local"
BL = Path(__file__).parent / "fixtures" / "packs" / "backlinks" / "ahrefs-wmt.csv"


@pytest.fixture(scope="module")
def rep():
    return run_entity(FIX)


def ids(rep, id_):
    return [f for f in rep.findings if f.id == id_]


def make(tmp_path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return tmp_path


def org_page(name="Acme Plumbing", sameas=None, extra_body="", title=None, head=""):
    ld = {"@context": "https://schema.org", "@type": "Organization", "name": name}
    if sameas is not None:
        ld["sameAs"] = sameas
    return (f"<html><head><title>{title or name}</title>{head}"
            f"<script type=\"application/ld+json\">{json.dumps(ld)}</script></head>"
            f"<body><h1>{name}</h1>{extra_body}</body></html>")


# --- fixture site, hand computed ----------------------------------------------------------------


def test_profiles_found_on_site(rep):
    got = {p["platform"]: p["url"] for p in rep.profiles}
    assert got == {
        "facebook": "https://www.facebook.com/dhakadental",
        "linkedin": "https://www.linkedin.com/company/dhaka-dental-care",
        "github": "https://github.com/dhakadental",
        "instagram": "https://www.instagram.com/dhakadental/",
    }


def test_sameas_coverage_findings(rep):
    missing = ids(rep, "entity.sameas.missing-linked-profile")
    assert sorted(f.message.split()[0] for f in missing) == ["github", "instagram"]
    assert len(ids(rep, "entity.sameas.config-not-in-schema")) == 1
    assert "x.com/dhakadental" in ids(rep, "entity.sameas.config-not-in-schema")[0].message
    assert len(ids(rep, "entity.sameas.not-linked-on-site")) == 1
    assert not ids(rep, "entity.sameas.no-organization")
    assert not ids(rep, "entity.sameas.none")
    assert rep.sameas["schema"] == ["https://www.facebook.com/dhakadental",
                                    "https://www.linkedin.com/company/dhaka-dental-care"]
    assert rep.sameas["config"] == ["https://www.facebook.com/dhakadental",
                                    "https://x.com/dhakadental"]


def test_name_variant_found_across_surfaces(rep):
    (f,) = ids(rep, "entity.name.variants")
    assert f.severity == "warning"
    assert "Dhaka Dental Clinic" in f.message and "contact.html" in f.message
    assert rep.consistency["name"]["homepage"] == {"title": True, "h1": True, "schema": True,
                                                   "about": True}


def test_description_overlap_is_computed_not_flagged(rep):
    d = rep.consistency["description"]
    assert d["threshold"] == 0.15
    pair = next(p for p in d["pairs"] if {p["a"], p["b"]} == {"schema", "about"})
    assert pair["overlap"] == pytest.approx(0.5)
    assert not ids(rep, "entity.description.divergent")


def test_everything_is_correlational_and_has_no_score(rep):
    assert {f.evidence for f in rep.findings} == {"[correlational]"}
    assert "score" not in json.dumps(rep.to_dict()).lower()
    assert rep.to_dict()["writes"] is False


def test_checklist_is_manual_and_unchecked(rep):
    by = {c["id"]: c for c in rep.checklist}
    assert {"wikidata", "wikipedia", "crunchbase", "linkedin", "github", "directories"} <= set(by)
    assert all(c["manual"] is True and c["checked"] is False for c in rep.checklist)
    assert by["linkedin"]["onSite"] == "https://www.linkedin.com/company/dhaka-dental-care"
    assert by["github"]["onSite"] == "https://github.com/dhakadental"
    assert by["wikidata"]["onSite"] is None
    assert "UNVERIFIED" in by["wikipedia"]["checkedOn"]
    assert "did not look" in by["wikidata"]["step"].lower() or "not looked up" in \
        by["wikidata"]["step"].lower()


def test_no_network_is_touched(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("network access attempted")
    monkeypatch.setattr(socket, "create_connection", boom)
    monkeypatch.setattr(socket.socket, "connect", boom)
    run_entity(FIX, backlinks=BL)


# --- outreach starting list ---------------------------------------------------------------------


def test_outreach_groups_by_tld_only():
    rep = run_entity(FIX, backlinks=BL)
    groups = {g["category"]: [(d["domain"], d["links"]) for d in g["domains"]]
              for g in rep.outreach["groups"]}
    assert groups == {
        "commercial/generic": [("alpha.com", 3)],
        "country: bd": [("epsilon.com.bd", 1)],
        "country: uk": [("beta.co.uk", 1)],
        "education": [("gamma.edu", 1)],
        "organisation": [("delta.org", 2)],
    }
    assert "starting list" in rep.outreach["label"].lower()
    assert "not contact" in rep.outreach["label"].lower()


def test_outreach_csv_shape_and_safety():
    rep = run_entity(FIX, backlinks=BL)
    rows = list(csv.reader(io.StringIO(rep.outreach_csv())))
    assert rows[0] == ["category", "tld", "domain", "links"]
    assert len(rows) == 6
    assert ["education", "edu", "gamma.edu", "1"] in rows


def test_no_outreach_without_backlinks(rep):
    assert rep.outreach is None


# --- hostile / edge input ----------------------------------------------------------------------


def test_missing_root_is_an_error(tmp_path):
    with pytest.raises(PackError):
        run_entity(tmp_path / "nope")


def test_empty_directory_reports_nothing_to_check(tmp_path):
    rep = run_entity(tmp_path)
    assert [f.id for f in rep.findings] == ["entity.site.no-pages"]
    assert not has_findings(rep.findings)


def test_organization_without_sameas(tmp_path):
    rep = run_entity(make(tmp_path, {"index.html": org_page()}))
    assert [f.id for f in rep.findings if f.id.startswith("entity.sameas")] == [
        "entity.sameas.none"]


def test_no_organization_markup(tmp_path):
    rep = run_entity(make(tmp_path, {"index.html": "<html><title>x</title><body>hi</body></html>"}))
    assert ids(rep, "entity.sameas.no-organization")


def test_invalid_and_duplicate_sameas(tmp_path):
    bad = ["javascript:alert(1)", "not a url", "https://x.com/acme", "https://x.com/acme"]
    rep = run_entity(make(tmp_path, {"index.html": org_page(sameas=bad)}))
    (inv,) = ids(rep, "entity.sameas.invalid")
    assert inv.severity == "warning" and "javascript:alert(1)" in inv.message
    assert len(ids(rep, "entity.sameas.duplicate")) == 1


def test_hidden_links_are_not_evidence(tmp_path):
    body = ('<a href="https://www.linkedin.com/company/acme" class="sr-only">in</a>'
            '<div hidden><a href="https://github.com/acme">gh</a></div>')
    rep = run_entity(make(tmp_path, {"index.html": org_page(sameas=[], extra_body=body)}))
    assert rep.profiles == []


def test_share_and_intent_links_are_not_profiles(tmp_path):
    body = ('<a href="https://twitter.com/intent/tweet?text=x">t</a>'
            '<a href="https://www.facebook.com/sharer.php?u=x">f</a>'
            '<a href="https://www.linkedin.com/shareArticle?url=x">l</a>'
            '<a href="https://github.com/acme/repo">repo is not an org page</a>')
    rep = run_entity(make(tmp_path, {"index.html": org_page(extra_body=body)}))
    assert rep.profiles == []


def test_bengali_name_is_consistent(tmp_path):
    rep = run_entity(make(tmp_path, {
        "index.html": org_page(name="ঢাকা ডেন্টাল কেয়ার", sameas=["https://x.com/dhaka"]),
        "about.html": "<html><head><title>পরিচিতি</title></head><body><h1>আমাদের কথা</h1>"
                      "<p>ঢাকা ডেন্টাল কেয়ার একটি পারিবারিক দন্ত চিকিৎসা কেন্দ্র।</p></body></html>"}))
    assert not ids(rep, "entity.name.variants")
    assert rep.consistency["name"]["homepage"]["about"] is True


def test_name_missing_from_title_and_about(tmp_path):
    rep = run_entity(make(tmp_path, {
        "index.html": org_page(title="Welcome"),
        "about.html": "<html><head><title>About</title></head><body><h1>Who we are</h1>"
                      "<p>We fix pipes.</p></body></html>"}))
    assert ids(rep, "entity.name.not-in-title") and ids(rep, "entity.name.not-on-about")


def test_divergent_descriptions(tmp_path):
    head = '<meta name="description" content="Industrial pumps and valves wholesale supplier">'
    ld_desc = ('<script type="application/ld+json">{"@context":"https://schema.org",'
               '"@type":"Organization","name":"Acme","description":"A bakery selling '
               'sourdough bread and pastries daily"}</script>')
    rep = run_entity(make(tmp_path, {"index.html":
                                     f"<html><head><title>Acme</title>{head}{ld_desc}</head>"
                                     "<body><h1>Acme</h1></body></html>"}))
    assert ids(rep, "entity.description.divergent")


def test_hostile_files_do_not_crash(tmp_path):
    (tmp_path / "bad.html").write_text('<script type="application/ld+json">{nope</script><p>x')
    (tmp_path / "nul.html").write_bytes(b"<html>\x00\x00<title>t</title>")
    (tmp_path / "deep.html").write_text("<div>" * 20000 + "x" + "</div>" * 20000)
    (tmp_path / "big.html").write_bytes(b"<p>" + b"a" * 3_000_000)
    outside = tmp_path.parent / (tmp_path.name + "-outside.html")
    outside.write_text(org_page(name="Outside Secret"))
    os.symlink(outside, tmp_path / "link.html")
    rep = run_entity(tmp_path)
    assert "Outside Secret" not in json.dumps(rep.to_dict())
    assert any("big.html" in n for n in rep.notes)
    assert any("bad.html" in n and "JSON-LD" in n for n in rep.notes)


def test_terminal_text_is_sanitised(tmp_path):
    rep = run_entity(make(tmp_path, {"index.html": org_page(
        name="Acme\x1b[31m\u202eEvil", sameas=["https://example.com/\x1b]0;pwn\x07"])}))
    text = rep.to_text()
    assert "\x1b" not in text and "\u202e" not in text and "\x07" not in text


# --- CLI ----------------------------------------------------------------------------------------


def test_cli_json_exit_code(capsys):
    assert main(["pack", "entity", "--root", str(FIX), "--json"]) == 1   # a warning exists
    data = json.loads(capsys.readouterr().out)
    assert any(f["id"] == "entity.name.variants" for f in data["findings"])


def test_cli_text_mentions_manual_and_no_lookups(capsys):
    main(["pack", "entity", "--root", str(FIX)])
    out = capsys.readouterr().out
    assert "MANUAL" in out and "no live lookups" in out.lower() and "[correlational]" in out


def test_cli_outreach_csv(capsys):
    assert main(["pack", "entity", "--root", str(FIX), "--backlinks", str(BL),
                 "--outreach-csv"]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0] == "category,tld,domain,links"
    assert main(["pack", "entity", "--root", str(FIX), "--outreach-csv"]) == 2


def test_cli_bad_root(capsys, tmp_path):
    assert main(["pack", "entity", "--root", str(tmp_path / "nope")]) == 2
    assert "omnirank:" in capsys.readouterr().err


def test_cli_writes_nothing(tmp_path):
    site = make(tmp_path / "s", {"index.html": org_page(sameas=["https://x.com/a"])})
    before = sorted(p.name for p in site.iterdir())
    main(["pack", "entity", "--root", str(site), "--json"])
    assert sorted(p.name for p in site.iterdir()) == before
