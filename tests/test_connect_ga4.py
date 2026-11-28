"""GA4: offline tag detection, Data API runReport client, Admin API reads, AI-referral segment.

No network: every request is mocked and an unmocked one raises."""
import json
import tomllib
from pathlib import Path

import httpx
import pytest
import respx
from omnirank.connect import ga4, secrets
from omnirank.connect.constants import GA4_ADMIN_BASE, GA4_DATA_BASE
from omnirank.connect.http import ApiClient, ApiError

TOKEN = "ya29.a0AfB_byC3kLmN0pQrStUvWxYz-1234567890_abcdefghijKLMNOPQRS"
ID = "G-ABCDE12345"
LOADER = f'<script async src="https://www.googletagmanager.com/gtag/js?id={ID}"></script>'
CONSENT = ("gtag('consent', 'default', {'ad_storage': 'denied', "
           "'analytics_storage': 'denied'});")
BASE_JS = "window.dataLayer = window.dataLayer || []; function gtag(){dataLayer.push(arguments);}"
GTM = ("<script>(function(w,d,s,l,i){w[l]=w[l]||[];w[l].push({'gtm.start':"
       "new Date().getTime(),event:'gtm.js'});var f=d.getElementsByTagName(s)[0],"
       "j=d.createElement(s);j.async=true;j.src="
       "'https://www.googletagmanager.com/gtm.js?id='+i;f.parentNode.insertBefore(j,f);"
       "})(window,document,'script','dataLayer','GTM-ABC1234');</script>")


@pytest.fixture(autouse=True)
def rx():
    secrets.forget_secrets()
    with respx.mock(assert_all_called=False) as router:
        yield router
    secrets.forget_secrets()


def page(*scripts, body="<p>নমস্কার</p>"):
    return f"<!doctype html><html><head>{''.join(scripts)}</head><body>{body}</body></html>"


def inline(js):
    return f"<script>{js}</script>"


def ids(findings):
    return sorted(f["id"] for f in findings)


def good():
    return page(inline(BASE_JS + CONSENT), LOADER,
                inline(f"gtag('js', new Date()); gtag('config', '{ID}');"))


# --- offline tag detection ----------------------------------------------------------------------

def test_a_clean_tag_has_no_problem_findings():
    res = ga4.analyze_tags(good(), path="index.html")
    assert [f for f in res["findings"] if f["severity"] != "info"] == []
    assert res["measurement_ids"] == [ID]


def test_every_finding_carries_an_evidence_tag_and_the_file():
    html = page(LOADER, LOADER, inline("gtag('config', 'UA-1234-1');"))
    res = ga4.analyze_tags(html, path="a/b.html")
    assert res["findings"]
    for f in res["findings"]:
        assert f["evidence"] in ("[standard]", "[guideline]", "[heuristic]")
        assert f["path"] == "a/b.html"
        assert f["severity"] in ("error", "warning", "info")


def test_duplicate_loader_for_the_same_id_is_flagged():
    html = page(inline(BASE_JS + CONSENT), LOADER, LOADER, inline(f"gtag('config', '{ID}');"))
    assert "ga4.tag.duplicate" in ids(ga4.analyze_tags(html)["findings"])


def test_duplicate_config_for_the_same_id_is_flagged():
    html = page(inline(BASE_JS + CONSENT), LOADER,
                inline(f"gtag('config', '{ID}'); gtag(\"config\", \"{ID}\");"))
    assert "ga4.tag.duplicate" in ids(ga4.analyze_tags(html)["findings"])


def test_two_different_ids_are_not_a_duplicate():
    other = "G-ZZZZZ99999"
    html = page(inline(BASE_JS + CONSENT), LOADER,
                inline(f"gtag('config', '{ID}'); gtag('config', '{other}');"))
    res = ga4.analyze_tags(html)
    assert "ga4.tag.duplicate" not in ids(res["findings"])
    assert res["measurement_ids"] == sorted([ID, other])


def test_gtm_and_gtag_together_is_flagged_as_possible_double_counting():
    html = page(GTM, inline(BASE_JS + CONSENT), LOADER, inline(f"gtag('config', '{ID}');"))
    res = ga4.analyze_tags(html)
    found = [f for f in res["findings"] if f["id"] == "ga4.tag.gtm-and-gtag"]
    assert found and found[0]["evidence"] == "[heuristic]"
    assert res["gtm_containers"] == ["GTM-ABC1234"]


def test_gtm_only_says_consent_and_ids_live_in_the_container():
    res = ga4.analyze_tags(page(GTM))
    assert "ga4.tag.gtm-only" in ids(res["findings"])
    assert "ga4.consent.missing" not in ids(res["findings"])
    assert "ga4.id.missing" not in ids(res["findings"])


def test_loader_without_an_id_and_no_config_is_a_missing_id():
    html = page(inline(BASE_JS + CONSENT),
                '<script async src="https://www.googletagmanager.com/gtag/js"></script>')
    assert "ga4.id.missing" in ids(ga4.analyze_tags(html)["findings"])


def test_loader_without_config_means_no_page_view():
    html = page(inline(BASE_JS + CONSENT), LOADER)
    assert "ga4.page-view.missing" in ids(ga4.analyze_tags(html)["findings"])


def test_universal_analytics_id_is_not_ga4():
    html = page(inline(BASE_JS + CONSENT), LOADER,
                inline(f"gtag('config', '{ID}'); gtag('config', 'UA-12345-1');"))
    assert "ga4.id.not-ga4" in ids(ga4.analyze_tags(html)["findings"])


@pytest.mark.parametrize("bad", ["g-abcde12345", "G-ABC$12345", "G-"])
def test_malformed_measurement_id_is_flagged(bad):
    html = page(inline(BASE_JS + CONSENT), inline(f"gtag('config', '{bad}');"))
    assert "ga4.id.invalid" in ids(ga4.analyze_tags(html)["findings"])


def test_other_google_tag_ids_are_noted_not_called_wrong():
    html = page(inline(BASE_JS + CONSENT), LOADER,
                inline(f"gtag('config', '{ID}'); gtag('config', 'AW-123456789');"))
    got = ids(ga4.analyze_tags(html)["findings"])
    assert "ga4.id.invalid" not in got and "ga4.id.not-ga4" not in got


def test_expected_id_mismatch_is_flagged():
    res = ga4.analyze_tags(good(), expect_id="G-OTHER00000")
    assert "ga4.id.unexpected" in ids(res["findings"])
    assert "ga4.id.unexpected" not in ids(ga4.analyze_tags(good(), expect_id=ID)["findings"])


def test_expect_id_itself_is_validated():
    with pytest.raises(ValueError):
        ga4.analyze_tags(good(), expect_id="UA-1-1")


def test_send_page_view_false_without_a_manual_page_view_is_flagged():
    html = page(inline(BASE_JS + CONSENT), LOADER,
                inline(f"gtag('config', '{ID}', {{ send_page_view: false }});"))
    assert "ga4.page-view.disabled" in ids(ga4.analyze_tags(html)["findings"])


def test_send_page_view_false_with_a_manual_page_view_is_fine():
    html = page(inline(BASE_JS + CONSENT), LOADER,
                inline(f"gtag('config', '{ID}', {{'send_page_view': false}});"
                       "gtag('event', 'page_view', {page_title: 'x'});"))
    assert "ga4.page-view.disabled" not in ids(ga4.analyze_tags(html)["findings"])


def test_missing_consent_default_is_flagged():
    html = page(inline(BASE_JS), LOADER, inline(f"gtag('config', '{ID}');"))
    found = [f for f in ga4.analyze_tags(html)["findings"] if f["id"] == "ga4.consent.missing"]
    assert found and found[0]["evidence"] == "[guideline]"


def test_consent_default_after_config_is_flagged():
    html = page(inline(BASE_JS), LOADER, inline(f"gtag('config', '{ID}');"), inline(CONSENT))
    got = ids(ga4.analyze_tags(html)["findings"])
    assert "ga4.consent.order" in got and "ga4.consent.missing" not in got


def test_no_tag_at_all_is_reported_as_info_only():
    res = ga4.analyze_tags(page())
    assert ids(res["findings"]) == ["ga4.tag.none"]
    assert res["findings"][0]["severity"] == "info"


# --- decoys are ignored conservatively ----------------------------------------------------------

@pytest.mark.parametrize("decoy", [
    f"<!-- {LOADER} <script>gtag('config', 'UA-1-1');</script> -->",
    f"<template>{LOADER}<script>gtag('config', 'UA-1-1');</script></template>",
    "<script type=\"application/ld+json\">{\"x\": \"gtag('config', 'UA-1-1')\"}</script>",
    "<script>var s = \"gtag('config', 'UA-1-1')\"; var t = `gtag('config', 'UA-1-1')`;</script>",
    "<script>// gtag('config', 'UA-1-1');\n/* gtag('config', 'UA-1-1'); */</script>",
    "<pre>gtag('config', 'UA-1-1');</pre><code>googletagmanager.com/gtag/js?id=UA-1-1</code>",
    ("<noscript><iframe src=\"https://www.googletagmanager.com/ns.html?id=GTM-ZZZ9999\">"
    "</iframe></noscript>"),
])
def test_decoys_do_not_count_as_tags(decoy):
    res = ga4.analyze_tags(good().replace("</body>", decoy + "</body>"))
    assert "ga4.id.not-ga4" not in ids(res["findings"])
    assert "ga4.tag.duplicate" not in ids(res["findings"])
    assert res["measurement_ids"] == [ID]
    assert res["gtm_containers"] == []


def test_non_javascript_typed_scripts_are_reported_not_analysed():
    html = good().replace("</body>", "<script type=\"text/plain\" data-category=\"analytics\">"
                                     "gtag('config', 'G-ZZZZZ99999');</script></body>")
    res = ga4.analyze_tags(html)
    assert res["measurement_ids"] == [ID]
    assert "ga4.tag.not-javascript" in ids(res["findings"])


def test_a_string_with_an_escaped_quote_does_not_leak_code_state():
    js = "var s = 'it\\'s gtag(\\'config\\', \\'UA-1-1\\')'; " + f"gtag('config', '{ID}');"
    html = page(inline(BASE_JS + CONSENT), LOADER, inline(js))
    res = ga4.analyze_tags(html)
    assert res["measurement_ids"] == [ID]
    assert "ga4.id.not-ga4" not in ids(res["findings"])


def test_an_escaped_double_quote_keeps_the_string_open():
    js = 'var s = "a\\" gtag(\'config\', \'UA-1-1\') \\"";' + f"gtag('config', '{ID}');"
    res = ga4.analyze_tags(page(inline(BASE_JS + CONSENT), LOADER, inline(js)))
    assert "ga4.id.not-ga4" not in ids(res["findings"])
    assert res["measurement_ids"] == [ID]


def test_an_unterminated_id_string_is_not_read_as_an_id():
    html = page(inline(BASE_JS + CONSENT), LOADER,
                inline(f"gtag('config', '{ID}');"), inline("gtag('config', 'UA-1-1"))
    res = ga4.analyze_tags(html)
    assert "ga4.id.not-ga4" not in ids(res["findings"])


def test_huge_or_hostile_html_is_bounded():
    html = page(inline("'" * 200_000 + "gtag('config', 'G-ABCDE12345');"))
    res = ga4.analyze_tags(html)         # must return quickly, never raise
    assert isinstance(res["findings"], list)
    with pytest.raises(ValueError, match="larger than"):
        ga4.analyze_tags("x" * (ga4.MAX_HTML_BYTES + 1))


def test_scan_reads_html_files_under_the_root_and_never_follows_symlinks(tmp_path):
    (tmp_path / "index.html").write_text(good(), encoding="utf-8")
    (tmp_path / "blog").mkdir()
    (tmp_path / "blog" / "post.html").write_text(page(LOADER, LOADER), encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "x.html").write_text(page(LOADER, LOADER), encoding="utf-8")
    outside = tmp_path.parent / "outside.html"
    outside.write_text(page(LOADER, LOADER), encoding="utf-8")
    (tmp_path / "link.html").symlink_to(outside)
    res = ga4.scan_tags(tmp_path)
    assert res["files_scanned"] == 2
    paths = {f["path"] for f in res["findings"]}
    assert "blog/post.html" in paths
    assert not any("node_modules" in p or "link.html" in p for p in paths)


# --- Data API -----------------------------------------------------------------------------------

def client():
    return ga4.Ga4Client(ApiClient(lambda: TOKEN, sleep=lambda s: None, rng=lambda: 1.0,
                                   allowed_hosts=ga4.GA4_API_HOSTS))


@pytest.mark.parametrize("raw,want", [("123", "properties/123"),
                                      ("properties/987654", "properties/987654")])
def test_property_id_is_normalised(raw, want):
    assert ga4.validate_property_id(raw) == want


@pytest.mark.parametrize("bad", ["", "abc", "properties/", "properties/12/../x", "12 3",
                                 "G-ABCDE12345", "1" * 30, "properties/1?x=y"])
def test_bad_property_ids_are_refused(bad):
    with pytest.raises(ga4.Ga4Error):
        ga4.validate_property_id(bad)


def report_page(rows, total, dims=("country",), metrics=("sessions",), **extra):
    return {"dimensionHeaders": [{"name": d} for d in dims],
            "metricHeaders": [{"name": m, "type": "TYPE_INTEGER"} for m in metrics],
            "rows": [{"dimensionValues": [{"value": v} for v in r[0]],
                      "metricValues": [{"value": v} for v in r[1]]} for r in rows],
            "rowCount": total, **extra}


def test_run_report_sends_the_documented_body_and_paginates_with_offset(rx):
    url = f"{GA4_DATA_BASE}/properties/123:runReport"
    route = rx.post(url).mock(side_effect=[
        httpx.Response(200, json=report_page([(["BD"], ["5"]), (["US"], ["4"])], 3)),
        httpx.Response(200, json=report_page([(["IN"], ["1"])], 3)),
    ])
    res = client().run_report("123", "2026-11-01", "2026-11-28", ["country"], ["sessions"],
                              page_size=2)
    assert [r["dimensions"]["country"] for r in res.rows] == ["BD", "US", "IN"]
    assert res.rows[0]["metrics"]["sessions"] == 5
    assert res.requests == 2 and not res.truncated
    first = json.loads(route.calls[0].request.content)
    second = json.loads(route.calls[1].request.content)
    assert first["dateRanges"] == [{"startDate": "2026-11-01", "endDate": "2026-11-28"}]
    assert first["dimensions"] == [{"name": "country"}]
    assert first["metrics"] == [{"name": "sessions"}]
    assert (first["offset"], first["limit"]) == (0, 2)
    assert second["offset"] == 2
    assert route.calls[0].request.headers["Authorization"] == f"Bearer {TOKEN}"


def test_run_report_stops_at_max_rows_and_says_truncated(rx):
    rx.post(f"{GA4_DATA_BASE}/properties/123:runReport").mock(return_value=httpx.Response(
        200, json=report_page([(["BD"], ["5"]), (["US"], ["4"])], 1000)))
    res = client().run_report("123", "2026-11-01", "2026-11-28", ["country"], ["sessions"],
                              page_size=2, max_rows=3)
    assert len(res.rows) == 3 and res.truncated


def test_run_report_skips_malformed_rows_and_never_guesses(rx):
    data = report_page([(["BD"], ["5"]), (["US"], ["-1"]), (["IN"], ["NaN"]),
                        (["FR"], ["abc"])], 4)
    data["rows"].append({"dimensionValues": "x"})
    data["rows"].append({"dimensionValues": [{"value": 1}], "metricValues": [{"value": "2"}]})
    rx.post(f"{GA4_DATA_BASE}/properties/123:runReport").mock(
        return_value=httpx.Response(200, json=data))
    res = client().run_report("123", "2026-11-01", "2026-11-28", ["country"], ["sessions"])
    assert [r["dimensions"]["country"] for r in res.rows] == ["BD"]
    assert res.skipped == 5


@pytest.mark.parametrize("bad", [
    {"rows": "nope", "rowCount": 1},
    {"rows": [], "rowCount": "1"},
    {"dimensionHeaders": [{"name": "city"}], "metricHeaders": [{"name": "sessions"}],
     "rows": [], "rowCount": 0},
])
def test_run_report_refuses_an_unusable_response(rx, bad):
    rx.post(f"{GA4_DATA_BASE}/properties/123:runReport").mock(
        return_value=httpx.Response(200, json=bad))
    with pytest.raises(ga4.Ga4Error):
        client().run_report("123", "2026-11-01", "2026-11-28", ["country"], ["sessions"])


def test_run_report_surfaces_thresholding(rx):
    rx.post(f"{GA4_DATA_BASE}/properties/123:runReport").mock(return_value=httpx.Response(
        200, json=report_page([], 0, metadata={"subjectToThresholding": True})))
    res = client().run_report("123", "2026-11-01", "2026-11-28", ["country"], ["sessions"])
    assert res.thresholded is True


@pytest.mark.parametrize("kw", [
    {"dimensions": ["userId"]}, {"metrics": ["totalRevenue"]},
    {"start": "2026-11-30"}, {"start": "2026-11-28", "end": "2026-11-01"},
    {"start": "yesterday"}, {"end": "2026-12-31"},
])
def test_run_report_validates_inputs_before_any_request(rx, kw):
    route = rx.route().mock(return_value=httpx.Response(200, json={}))
    args = {"start": "2026-11-01", "end": "2026-11-28", "dimensions": ["country"],
            "metrics": ["sessions"], **kw}
    with pytest.raises(ga4.Ga4Error):
        client().run_report("123", args["start"], args["end"], args["dimensions"],
                            args["metrics"])
    assert not route.called


def test_landing_page_values_are_scrubbed_of_email_addresses(rx):
    rx.post(f"{GA4_DATA_BASE}/properties/123:runReport").mock(return_value=httpx.Response(
        200, json=report_page([(["/thanks/ana@example.com/"], ["2"]), (["/বাংলা/"], ["1"])],
                              2, dims=("landingPage",))))
    res = client().run_report("123", "2026-11-01", "2026-11-28", ["landingPage"], ["sessions"])
    values = [r["dimensions"]["landingPage"] for r in res.rows]
    assert "ana@example.com" not in json.dumps(values)
    assert "/বাংলা/" in values


def test_presets_use_documented_names_and_the_organic_filter():
    dims, metrics, flt = ga4.preset("organic-landing")
    assert dims == ["landingPage"]
    assert set(metrics) == {"sessions", "engagedSessions", "keyEvents"}
    assert flt == {"filter": {"fieldName": "sessionDefaultChannelGroup",
                              "stringFilter": {"matchType": "EXACT",
                                               "value": "Organic Search"}}}
    for name in ga4.PRESETS:
        d, m, _ = ga4.preset(name)
        assert set(d) <= set(ga4.GA4_DIMENSIONS) and set(m) <= set(ga4.GA4_METRICS)


def test_ai_referral_preset_filters_on_the_listed_sources():
    data = ga4.load_ai_referrers()
    dims, _, flt = ga4.preset("ai-referrals")
    assert dims == ["sessionSource"]
    values = flt["filter"]["inListFilter"]["values"]
    assert "chatgpt.com" in values and "perplexity.ai" in values
    assert set(values) == {s for e in data["entries"] for s in e["session_sources"]}


def test_ai_referral_summary_is_a_lower_bound_with_the_caveat():
    rows = [{"dimensions": {"sessionSource": "chatgpt.com"},
             "metrics": {"sessions": 7, "engagedSessions": 5, "keyEvents": 1}},
            {"dimensions": {"sessionSource": "chat.openai.com"},
             "metrics": {"sessions": 1, "engagedSessions": 1, "keyEvents": 0}},
            {"dimensions": {"sessionSource": "claude.ai"},
             "metrics": {"sessions": 2, "engagedSessions": 2, "keyEvents": 0}}]
    s = ga4.ai_referral_summary(rows, ga4.load_ai_referrers())
    assert s["lower_bound"] is True
    assert "lower bound" in s["caveat"].lower() and "referrer" in s["caveat"].lower()
    by = {a["name"]: a for a in s["by_assistant"]}
    assert by["ChatGPT"]["sessions"] == 8 and by["Claude"]["sessions"] == 2
    assert s["total_sessions_at_least"] == 10


def test_ai_referrers_file_is_inside_the_package_and_in_package_data():
    import omnirank
    pkg = Path(omnirank.__file__).parent
    path = pkg / "data" / "ai_referrers.json"
    assert path.is_file()
    pyproject = tomllib.loads((pkg.parent / "pyproject.toml").read_text())
    patterns = pyproject["tool"]["setuptools"]["package-data"]["omnirank"]
    assert any(Path("data/ai_referrers.json").match(p) for p in patterns)


def test_ai_referrers_entries_are_dated_and_sourced():
    data = ga4.load_ai_referrers()
    assert data["checked_on"]
    for e in data["entries"]:
        assert e["checked_on"] and e["source"].startswith("https://")
        assert e["session_sources"] and all(s == s.lower() for s in e["session_sources"])


def test_ai_referrers_loader_rejects_a_malformed_file(tmp_path):
    bad = tmp_path / "r.json"
    bad.write_text(json.dumps({"entries": [{"name": "x"}]}))
    with pytest.raises(ga4.Ga4Error):
        ga4.load_ai_referrers(bad)


# --- Admin API (read-only) ---------------------------------------------------------------------

def test_data_streams_are_listed_with_measurement_ids(rx):
    rx.get(f"{GA4_ADMIN_BASE}/properties/123/dataStreams").mock(return_value=httpx.Response(
        200, json={"dataStreams": [
            {"name": "properties/123/dataStreams/9", "type": "WEB_DATA_STREAM",
             "displayName": "Web", "webStreamData": {"measurementId": ID,
                                                     "defaultUri": "https://example.com"}},
            {"name": "properties/123/dataStreams/8", "type": "ANDROID_APP_DATA_STREAM"},
            "junk"]}))
    streams = client().list_data_streams("123")
    assert streams[0]["measurementId"] == ID
    assert streams[1]["measurementId"] is None
    assert len(streams) == 2


def test_data_streams_follow_next_page_token(rx):
    route = rx.get(f"{GA4_ADMIN_BASE}/properties/123/dataStreams").mock(side_effect=[
        httpx.Response(200, json={"dataStreams": [{"name": "a", "type": "WEB_DATA_STREAM"}],
                                  "nextPageToken": "t2"}),
        httpx.Response(200, json={"dataStreams": [{"name": "b", "type": "WEB_DATA_STREAM"}]}),
    ])
    assert [s["name"] for s in client().list_data_streams("123")] == ["a", "b"]
    assert route.calls[1].request.url.params["pageToken"] == "t2"


def test_key_events_are_listed(rx):
    rx.get(f"{GA4_ADMIN_BASE}/properties/123/keyEvents").mock(return_value=httpx.Response(
        200, json={"keyEvents": [{"name": "properties/123/keyEvents/1", "eventName":
                                  "purchase", "countingMethod": "ONCE_PER_EVENT",
                                  "custom": False}]}))
    assert client().list_key_events("123")[0]["eventName"] == "purchase"


def test_search_console_link_is_guidance_only_and_sends_nothing(rx):
    route = rx.route().mock(return_value=httpx.Response(200, json={}))
    text = ga4.search_console_link_guidance("properties/123")
    assert not route.called
    assert "Search Console" in text and "not" in text.lower()


def test_the_client_never_writes(rx):
    """Read-only: only runReport POSTs and Admin GETs; no Measurement Protocol."""
    route = rx.route().mock(return_value=httpx.Response(200, json={"rows": [], "rowCount": 0}))
    c = client()
    c.run_report("123", "2026-11-01", "2026-11-28", ["country"], ["sessions"])
    c.list_data_streams("123")
    c.list_key_events("123")
    for call in route.calls:
        req = call.request
        assert req.method == "GET" or req.url.path.endswith(":runReport")
    src = Path(ga4.__file__).read_text()
    assert "mp/collect" not in src and "api_secret" not in src


def test_a_bearer_token_only_reaches_analytics_hosts(rx):
    route = rx.route().mock(return_value=httpx.Response(200, json={}))
    with pytest.raises(ApiError, match="not an allowed host"):
        client().api.request("GET", "https://evil.example/x")
    assert not route.called
