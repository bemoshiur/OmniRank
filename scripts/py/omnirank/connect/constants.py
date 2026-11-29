"""Facts about Google's APIs that can go stale: endpoints, scopes, quotas, setup names.

Every value here was read from the official page named next to it on ``CHECKED_ON``.
Nothing here is checked live at run time. When Google changes a value, change it here
(and the date), not at the call sites. Values that could NOT be confirmed on an official
page are marked ``UNVERIFIED`` in their comment.
"""
from __future__ import annotations

CHECKED_ON = "2026-11-29"

# --- Search Console API --------------------------------------------------------------------
# https://developers.google.com/webmaster-tools/v1/api_reference_index (checked 2026-11-29)
WEBMASTERS_BASE = "https://www.googleapis.com/webmasters/v3"
# https://developers.google.com/webmaster-tools/v1/urlInspection.index/inspect
URL_INSPECTION_ENDPOINT = "https://searchconsole.googleapis.com/v1/urlInspection/index:inspect"

# https://developers.google.com/webmaster-tools/v1/how-tos/authorizing
SCOPE_GSC_READONLY = "https://www.googleapis.com/auth/webmasters.readonly"
SCOPE_GSC_WRITE = "https://www.googleapis.com/auth/webmasters"
# https://developers.google.com/site-verification/v1/webResource/getToken
SCOPE_SITE_VERIFICATION = "https://www.googleapis.com/auth/siteverification.verify_only"
SITE_VERIFICATION_TOKEN_ENDPOINT = "https://www.googleapis.com/siteVerification/v1/token"
SITE_VERIFICATION_METHODS = ("FILE", "META", "DNS_TXT")

# https://developers.google.com/webmaster-tools/v1/searchanalytics/query
SEARCH_ANALYTICS_DIMENSIONS = ("query", "page", "country", "device", "date", "searchAppearance")
SEARCH_ANALYTICS_TYPES = ("web", "image", "video", "news", "discover", "googleNews")
SEARCH_ANALYTICS_MAX_ROW_LIMIT = 25_000

# https://developers.google.com/webmaster-tools/limits (checked 2026-11-29):
# URL Inspection, per site: "2000 QPD" and "600 QPM". The page shows no last-updated date.
URL_INSPECTION_DAILY_LIMIT_PER_SITE = 2000
URL_INSPECTION_PER_MINUTE_LIMIT_PER_SITE = 600
QUOTA_SOURCE = "https://developers.google.com/webmaster-tools/limits"
# Google quota days reset at midnight Pacific time. UNVERIFIED for this specific API: the
# limits page does not say which time zone its "per day" uses.
QUOTA_TIMEZONE = "America/Los_Angeles"

# --- Indexing API ---------------------------------------------------------------------------
# https://developers.google.com/search/apis/indexing-api/v3/quickstart (checked 2026-11-29):
# "The Indexing API can only be used to crawl pages with either JobPosting or BroadcastEvent
# embedded in a VideoObject."
INDEXING_API_ALLOWED_TYPES = ("JobPosting", "BroadcastEvent")
INDEXING_API_SOURCE = "https://developers.google.com/search/apis/indexing-api/v3/quickstart"

# --- OAuth ----------------------------------------------------------------------------------
# https://developers.google.com/identity/protocols/oauth2/limited-input-device
TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
DEVICE_CODE_ENDPOINT = "https://oauth2.googleapis.com/device/code"
DEVICE_GRANT_TYPE = "urn:ietf:params:oauth:grant-type:device_code"
# The same page lists the ONLY scopes the device flow accepts. Search Console scopes are not
# among them (checked 2026-11-29), so `connect gsc login --device` refuses.
DEVICE_FLOW_ALLOWED_SCOPES = (
    "email", "openid", "profile",
    "https://www.googleapis.com/auth/drive.appdata",
    "https://www.googleapis.com/auth/drive.file",
    "https://www.googleapis.com/auth/youtube",
    "https://www.googleapis.com/auth/youtube.readonly",
)
DEVICE_FLOW_SOURCE = "https://developers.google.com/identity/protocols/oauth2/limited-input-device"
# Desktop ("installed") apps: loopback redirect with PKCE.
# https://developers.google.com/identity/protocols/oauth2/native-app
AUTH_ENDPOINT = "https://accounts.google.com/o/oauth2/v2/auth"

# --- Google Cloud setup (spec 10.2) ---------------------------------------------------------
# (display name, service id, page the name/host was read from)
CLOUD_APIS = (
    ("Google Search Console API", "searchconsole.googleapis.com",
     "https://developers.google.com/webmaster-tools/v1/how-tos/authorizing"),
    ("Google Analytics Data API", "analyticsdata.googleapis.com",
     ("https://developers.google.com/analytics/devguides/reporting/data/v1/"
      "quickstart-client-libraries")),
    # UNVERIFIED: service id taken from Google's API naming; the page was not fetched.
    ("Google Analytics Admin API", "analyticsadmin.googleapis.com",
     "https://developers.google.com/analytics/devguides/config/admin/v1"),
    # The PSI page names no console API; the service id below is UNVERIFIED.
    ("PageSpeed Insights API", "pagespeedonline.googleapis.com",
     "https://developers.google.com/speed/docs/insights/v5/get-started"),
    ("Chrome UX Report API", "chromeuxreport.googleapis.com",
     "https://developer.chrome.com/docs/crux/api"),
)
CLOUD_CONSOLE = "https://console.cloud.google.com/"
CLOUD_CREDENTIALS_PAGE = "https://console.cloud.google.com/apis/credentials"

# Hosts each Google connector may send a bearer token to (ApiClient(allowed_hosts=...)).
GOOGLE_API_HOSTS = ("www.googleapis.com", "searchconsole.googleapis.com")

# --- Google Analytics 4 (spec 10.3), checked 2026-11-29 -------------------------------------
# https://developers.google.com/analytics/devguides/reporting/data/v1/rest/v1beta/properties/runReport
#   "POST https://analyticsdata.googleapis.com/v1beta/{property=properties/*}:runReport";
#   scopes analytics.readonly or analytics; limit default 10,000, at most 250,000 rows per
#   request; offset is zero-based.
GA4_DATA_BASE = "https://analyticsdata.googleapis.com/v1beta"
GA4_DATA_SOURCE = ("https://developers.google.com/analytics/devguides/reporting/data/v1/rest/"
                   "v1beta/properties/runReport")
GA4_MAX_LIMIT = 250_000
# https://developers.google.com/analytics/devguides/config/admin/v1/rest (checked 2026-11-29):
#   GET /v1beta/{parent=properties/*}/dataStreams and /v1beta/{parent=properties/*}/keyEvents.
#   The list-response field names (dataStreams, keyEvents, nextPageToken) follow Google's
#   standard List pattern; the method pages did not show them: UNVERIFIED.
GA4_ADMIN_BASE = "https://analyticsadmin.googleapis.com/v1beta"
GA4_ADMIN_SOURCE = "https://developers.google.com/analytics/devguides/config/admin/v1/rest"
# No Admin API method that lists Search Console links was found in the v1beta or v1alpha
# reference on 2026-11-29 (properties.searchConsoleLinks.list returned 404), so OmniRank
# prints where to look instead of calling an undocumented endpoint.
GA4_SEARCH_CONSOLE_LINK_API = None
SCOPE_GA4_READONLY = "https://www.googleapis.com/auth/analytics.readonly"
GA4_API_HOSTS = ("analyticsdata.googleapis.com", "analyticsadmin.googleapis.com")
# https://developers.google.com/analytics/devguides/reporting/data/v1/api-schema
# (checked 2026-11-29: every name below is listed, none deprecated; `conversions` is not
# listed, so `keyEvents` is used).
GA4_DIMENSIONS = ("sessionDefaultChannelGroup", "landingPage", "country", "deviceCategory",
                  "sessionSource", "sessionSourceMedium", "date")
GA4_METRICS = ("sessions", "engagedSessions", "keyEvents")
# Tag rules: https://developers.google.com/tag-platform/security/guides/consent (the
# `gtag('consent', 'default', ...)` command must run "before any commands" that send
# measurement data) and https://developers.google.com/analytics/devguides/collection/ga4/views
# (the `config` command "sends a pageview by default"; `send_page_view: false` turns it off).
GA4_CONSENT_SOURCE = "https://developers.google.com/tag-platform/security/guides/consent"
GA4_PAGE_VIEW_SOURCE = "https://developers.google.com/analytics/devguides/collection/ga4/views"
# The usual measurement ID shape "G-" + 10 upper-case letters/digits is NOT stated on either
# page (UNVERIFIED); OmniRank only flags IDs that clearly are not GA4 ("UA-", lower case,
# characters outside A-Z0-9) and IDs that differ from --expect-id.

# --- Bing Webmaster Tools (spec 10.4), checked 2026-11-29 ------------------------------------
# https://learn.microsoft.com/en-us/bingwebmaster/getting-started and the method pages of
# https://learn.microsoft.com/en-us/dotnet/api/microsoft.bing.webmaster.api.interfaces.iwebmasterapi
# JSON endpoint: https://ssl.bing.com/webmaster/api.svc/json/<Method>?apikey=<key>. The API
# key is documented ONLY as the `apikey` query parameter (the alternative is OAuth 2.0, not
# implemented here), so the key travels in the query string; redact() masks it everywhere.
BING_BASE = "https://ssl.bing.com/webmaster/api.svc/json"
BING_API_HOSTS = ("ssl.bing.com",)
BING_KEY_PARAM = "apikey"
BING_SOURCE = ("https://learn.microsoft.com/en-us/dotnet/api/"
               "microsoft.bing.webmaster.api.interfaces.iwebmasterapi")
# SubmitUrlBatch remarks: "The max number of urls that can be submitted in a batch is 500
# unless it exceeds the available quota. GetUrlSubmissionQuota should be called".
BING_MAX_URLS_PER_BATCH = 500
# No Bing Webmaster API method imports sites from Google Search Console (none in the method
# list, checked 2026-11-29); `connect bing import-gsc` prints the guided steps instead.

# --- IndexNow (spec 10.5), checked 2026-11-29 -------------------------------------------------
# https://www.indexnow.org/documentation: key 8-128 characters of a-z, A-Z, 0-9 and '-';
# key file `{key}.txt` (UTF-8) at the site root containing the key; POST JSON
# {host, key, keyLocation, urlList}; up to 10,000 URLs per POST; URLs must belong to `host`
# (else 422). https://www.indexnow.org/faq: global endpoint https://api.indexnow.org/indexnow,
# submissions are shared with every participating engine, "Do not resubmit unchanged URLs".
# Google is not listed as a participant (spec 10.5: Google does not use IndexNow).
INDEXNOW_ENDPOINT = "https://api.indexnow.org/indexnow"
INDEXNOW_HOSTS = ("api.indexnow.org",)
INDEXNOW_MAX_URLS_PER_REQUEST = 10_000
INDEXNOW_KEY_MIN, INDEXNOW_KEY_MAX = 8, 128
INDEXNOW_SOURCE = "https://www.indexnow.org/documentation"
INDEXNOW_FAQ = "https://www.indexnow.org/faq"
INDEXNOW_RESPONSES = {
    200: "OK: the URLs were received",
    202: "Accepted: the URLs were received; the key is still being validated",
    400: "Bad request: invalid format",
    403: "Forbidden: the key is not valid (key file not found, or it does not contain the key)",
    422: "Unprocessable: a URL does not belong to the host, or the key does not match the "
         "protocol",
    429: "Too many requests: the engine is rate-limiting this site (possible spam)",
}

# --- Yandex Webmaster API v4 (spec 10.6), checked 2026-11-29 --------------------------------
# Official reference pages read on 2026-11-29 (https://yandex.com/dev/webmaster/doc/en/):
#   reference/user (GET /v4/user -> {"user_id"}), reference/hosts (GET .../hosts),
#   reference/hosts-add-site (POST .../hosts, body {"host_url"} -> 201 {"host_id"}),
#   reference/host-verification-get / host-verification-post / concepts/verification,
#   reference/host-id-summary (GET .../hosts/{host-id}/summary),
#   reference/host-user-added-sitemaps-get and -post.
YANDEX_BASE = "https://api.webmaster.yandex.net/v4"
YANDEX_HOSTS = ("api.webmaster.yandex.net",)
YANDEX_SOURCE = "https://yandex.com/dev/webmaster/doc/en/"
# Authorization header: the Yandex Webmaster pages say only that the token is accepted "in
# the Authorization HTTP header" (no scheme shown). The scheme `OAuth` is taken from Yandex's
# own Turbo API page (tech.yandex.com/dev/turbo/doc/api/oauth.html: `Authorization: OAuth
# oauth_token`), found through search on 2026-11-29: UNVERIFIED for the Webmaster API itself.
YANDEX_AUTH_SCHEME = "OAuth"
# OAuth scopes `webmaster:hostinfo` (reads) and `webmaster:verify` (verification, add host)
# are named only in the Russian guide's search summary: UNVERIFIED (the English page names none).
YANDEX_SCOPES = ("webmaster:hostinfo", "webmaster:verify")
YANDEX_OAUTH_GUIDE = "https://yandex.com/dev/webmaster/doc/en/tasks/how-to-get-oauth"
# POST .../verification?verification_type=<one of>
YANDEX_VERIFICATION_TYPES = ("DNS", "HTML_FILE", "META_TAG")
# Verification placement (concepts/verification): meta name `yandex-verification`; HTML file
# `yandex_<code>.html` in the site root (Yandex's English API page shows a garbled pattern
# "yandex_<confirmation code.>html"; the support page and the file's `.html` extension read
# as `yandex_<code>.html`: the exact file name is shown by Yandex Webmaster itself, so
# OmniRank tells the owner to compare); DNS TXT value `yandex-verification: <code>`.
YANDEX_META_NAME = "yandex-verification"
YANDEX_FILE_PREFIX = "yandex_"
YANDEX_TXT_PREFIX = "yandex-verification: "
YANDEX_VERIFICATION_STATES = ("NONE", "VERIFIED", "IN_PROGRESS", "VERIFICATION_FAILED",
                              "INTERNAL_ERROR")
# Sitemap list paging: `limit` 1..100 (default 100), `offset` = the sitemap id to start after.
YANDEX_SITEMAPS_PAGE = 100
# Hosts limit stated on the add-site page: 1703 sites per user. Rate limits: UNVERIFIED (not
# found on the pages read); OmniRank honours 429/Retry-After like every connector.
YANDEX_HOSTS_LIMIT = 1703

# --- Naver Search Advisor (spec 10.6), checked 2026-11-29 -------------------------------------
# https://searchadvisor.naver.com could NOT be fetched from this environment on 2026-11-29
# (the fetch tool refused the host), so NOTHING below is read from a Naver official page.
# The facts come from third-party guides found by search (Wix support, inblog.ai) and are
# marked UNVERIFIED where used. No official API for site verification, sitemap or RSS
# submission was found; `connect naver` therefore calls NO Naver endpoint.
NAVER_CONSOLE = "https://searchadvisor.naver.com/"         # UNVERIFIED (not fetched)
NAVER_META_NAME = "naver-site-verification"                # UNVERIFIED (third-party guides)
# Crawler tokens: UNVERIFIED. Naver's own documentation could not be read (the fetch tool
# refused its hosts), and the owner's spec does not name them. `Yeti` (Naver's main search
# robot; user agent ends "compatible; Yeti/1.1; +https://naver.me/spd") and the older
# `NaverBot` appear only in third-party crawler directories found by search on 2026-11-29:
# https://51degrees.com/blog/naver-crawlers-2026, https://darkvisitors.com/agents/yeti-by-naver,
# https://knownagents.com/agents/yeti and https://knownagents.com/agents/naverbot. One
# directory even claims Yeti ignores robots.txt, so `connect naver check` reports what
# robots.txt says for these names tagged "[experimental]" and labelled "UNVERIFIED token", never as a
# verified Naver rule. Confirm the names in Naver's console help or your server logs.
NAVER_CRAWLER_TOKENS = ("Yeti", "NaverBot")
# Sitemap limits are the sitemaps.org protocol (https://www.sitemaps.org/protocol.html):
# at most 50,000 URLs and 50 MB (52,428,800 bytes) uncompressed per file. Naver's own limits
# were not read: UNVERIFIED that Naver applies the same numbers.
SITEMAP_MAX_URLS = 50_000
SITEMAP_MAX_BYTES = 52_428_800
SITEMAP_SOURCE = "https://www.sitemaps.org/protocol.html"
