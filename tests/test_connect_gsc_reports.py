"""Derived Search Console reports: pure functions over validated rows (no network)."""
import pytest
import respx
from omnirank.connect import gsc_reports as rep
from omnirank.connect.gsc import GscRow


@pytest.fixture(autouse=True)
def _no_network():
    """Every request must be mocked: an unmocked one raises instead of leaving the machine."""
    with respx.mock(assert_all_called=False):
        yield


def r(clicks, imp, pos, **dims):
    return GscRow(dims, float(clicks), float(imp), (clicks / imp) if imp else 0.0, float(pos))


# --- striking distance --------------------------------------------------------------------------

def test_striking_distance_keeps_positions_8_to_20_inclusive_with_enough_impressions():
    rows = [r(1, 100, 7.9, page="/a", query="q1"),
            r(1, 100, 8.0, page="/b", query="q2"),
            r(1, 100, 20.0, page="/c", query="q3"),
            r(1, 100, 20.1, page="/d", query="q4"),
            r(0, 9, 12.0, page="/e", query="q5"),
            r(2, 500, 15.0, page="/f", query="বাংলা প্রশ্ন")]
    out = rep.striking_distance(rows, ["page", "query"], min_impressions=10)
    assert [(o["page"], o["query"]) for o in out] == [
        ("/f", "বাংলা প্রশ্ন"), ("/b", "q2"), ("/c", "q3")]
    assert out[0]["position"] == 15.0 and out[0]["impressions"] == 500


def test_striking_distance_aggregates_with_impression_weighted_position():
    rows = [r(0, 100, 6.0, page="/a", country="usa"), r(0, 300, 14.0, page="/a", country="bgd")]
    out = rep.striking_distance(rows, ["page", "country"])
    assert out == [{"page": "/a", "query": None, "clicks": 0.0, "impressions": 400.0,
                    "position": 12.0}]


def test_striking_distance_needs_the_page_dimension():
    assert rep.striking_distance([r(1, 100, 10, query="q")], ["query"]) is None


# --- low CTR -------------------------------------------------------------------------------------

def band_rows(ctrs, pos, prefix):
    return [r(round(c * 1000), 1000, pos, query=f"{prefix}{i}") for i, c in enumerate(ctrs)]


def test_low_ctr_compares_each_query_with_its_own_position_band_median():
    rows = band_rows([0.10, 0.10, 0.10, 0.12, 0.02], 2.0, "top") + \
        band_rows([0.03, 0.03, 0.03], 15.0, "far")
    out = rep.low_ctr(rows, ["query"], min_impressions=100, ratio=0.5, min_band_size=5)
    assert [f["query"] for f in out["flagged"]] == ["top4"]
    f = out["flagged"][0]
    assert f["band"] == "1-3" and f["band_median_ctr"] == pytest.approx(0.10)
    assert f["ctr"] == pytest.approx(0.02)
    assert out["bands"]["1-3"]["queries"] == 5
    assert "11-20" in out["not_evaluated_bands"]       # only 3 queries: no median claimed


def test_low_ctr_ignores_queries_below_min_impressions():
    rows = band_rows([0.10] * 5, 2.0, "top") + [r(0, 50, 2.0, query="rare")]
    out = rep.low_ctr(rows, ["query"], min_impressions=100)
    assert out["flagged"] == []


def test_low_ctr_aggregates_a_query_across_pages():
    rows = band_rows([0.10] * 4, 2.0, "top") + [r(1, 300, 2.0, query="split", page="/a"),
                                                r(1, 300, 2.0, query="split", page="/b")]
    out = rep.low_ctr(rows, ["query", "page"], min_impressions=100)
    assert [f["query"] for f in out["flagged"]] == ["split"]
    assert out["flagged"][0]["impressions"] == 600


def test_low_ctr_needs_the_query_dimension():
    assert rep.low_ctr([r(1, 100, 1, page="/a")], ["page"]) is None


@pytest.mark.parametrize("pos, band", [(1, "1-3"), (3.4, "1-3"), (3.5, "4-7"), (7.49, "4-7"),
                                       (8, "8-10"), (10.4, "8-10"), (11, "11-20"),
                                       (20.4, "11-20"), (20.5, "21+"), (90, "21+")])
def test_position_bands(pos, band):
    assert rep.position_band(pos) == band


# --- countries / devices ---------------------------------------------------------------------------

def test_top_breakdown_sums_and_recomputes_ctr_and_weighted_position():
    rows = [r(10, 100, 2.0, country="bgd", query="a"), r(30, 100, 4.0, country="bgd", query="b"),
            r(5, 400, 10.0, country="usa", query="a")]
    out = rep.top_breakdown(rows, ["country", "query"], "country", limit=10)
    assert out[0] == {"country": "bgd", "clicks": 40.0, "impressions": 200.0, "ctr": 0.2,
                      "position": 3.0}
    assert out[1]["country"] == "usa" and out[1]["ctr"] == pytest.approx(0.0125)


def test_top_breakdown_needs_the_dimension_and_respects_limit():
    rows = [r(i, 10, 1, device=d) for i, d in enumerate(["DESKTOP", "MOBILE", "TABLET"])]
    assert rep.top_breakdown(rows, ["device"], "country") is None
    assert [o["device"] for o in rep.top_breakdown(rows, ["device"], "device", limit=2)] == [
        "TABLET", "MOBILE"]


# --- coverage by template -------------------------------------------------------------------------

@pytest.mark.parametrize("url, template", [
    ("https://ex.com/", "/"), ("https://ex.com", "/"), ("https://ex.com/about", "/*"),
    ("https://ex.com/blog/post-1", "/blog/*"), ("https://ex.com/blog/2026/11/x", "/blog/*"),
    ("https://ex.com/ব্লগ/পোস্ট", "/ব্লগ/*"), ("not a url", "(unparseable)"),
])
def test_template_of(url, template):
    assert rep.template_of(url) == template


def test_coverage_by_template_counts_states_per_template():
    inspections = [
        {"url": "https://ex.com/blog/a", "verdict": "PASS",
         "coverageState": "Submitted and indexed"},
        {"url": "https://ex.com/blog/b", "verdict": "NEUTRAL",
         "coverageState": "Crawled - currently not indexed"},
        {"url": "https://ex.com/about", "verdict": "PASS", "coverageState": "Submitted and indexed"},
        {"url": "https://ex.com/blog/c", "verdict": None, "coverageState": None},
    ]
    out = rep.coverage_by_template(inspections)
    assert out["/blog/*"]["urls"] == 3
    assert out["/blog/*"]["verdict"] == {"PASS": 1, "NEUTRAL": 1, "(missing)": 1}
    assert out["/blog/*"]["coverageState"]["Crawled - currently not indexed"] == 1
    assert out["/*"]["urls"] == 1


# --- cannibalization reuse and the combined report -------------------------------------------------

def test_cannibalization_reuses_the_blog_pack_computation():
    rows = [r(5, 100, 3, query="seo tool", page="https://ex.com/a"),
            r(2, 80, 6, query="seo tool", page="https://ex.com/b"),
            r(1, 5, 9, query="other", page="https://ex.com/a")]
    out = rep.cannibalization(rows, ["query", "page"])
    assert len(out) == 1 and out[0]["query"] == "seo tool"
    assert [p["page"] for p in out[0]["pages"]] == ["https://ex.com/a", "https://ex.com/b"]


def test_cannibalization_skips_non_integer_clicks_rather_than_rounding():
    rows = [r(5, 100, 3, query="q", page="https://ex.com/a"),
            GscRow({"query": "q", "page": "https://ex.com/b"}, 2.5, 80.0, 0.03, 6.0)]
    assert rep.cannibalization(rows, ["query", "page"]) == []


def test_build_report_says_what_it_could_not_run():
    rows = [r(1, 100, 10, query="q")]
    out = rep.build_report(rows, ["query"], inspections=None)
    assert out["striking_distance"] is None
    notes = " ".join(out["not_run"])
    assert "page" in notes and "country" in notes and "device" in notes
    assert "inspection" in notes
    assert out["low_ctr"] is not None
