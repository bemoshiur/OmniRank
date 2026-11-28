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
