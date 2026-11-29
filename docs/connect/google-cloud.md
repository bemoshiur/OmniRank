# Google Cloud setup for connectors

New in v0.5.0. `omnirank connect google-cloud` prints these steps; it changes nothing in your
Google Cloud project. `omnirank doctor` then checks what you set up.

## Steps

1. **Create or select a project** at https://console.cloud.google.com/.
2. **Enable the APIs** you will use (APIs & Services > Library). Only the Search Console
   API is used by an OmniRank command in this release; the others are for planned
   connectors.

   | API | Service | Source read on 2026-11-29 |
   |---|---|---|
   | Google Search Console API | `searchconsole.googleapis.com` | [authorizing](https://developers.google.com/webmaster-tools/v1/how-tos/authorizing) (name); the URL Inspection endpoint host |
   | Google Analytics Data API | `analyticsdata.googleapis.com` | [Data API quickstart](https://developers.google.com/analytics/devguides/reporting/data/v1/quickstart-client-libraries) |
   | Google Analytics Admin API | `analyticsadmin.googleapis.com` | UNVERIFIED: the service id follows Google's naming; the page was not fetched |
   | PageSpeed Insights API | `pagespeedonline.googleapis.com` | [PSI get started](https://developers.google.com/speed/docs/insights/v5/get-started) shows the `pagespeedonline` endpoint; the console name is UNVERIFIED |
   | Chrome UX Report API | `chromeuxreport.googleapis.com` | [CrUX API](https://developer.chrome.com/docs/crux/api) (needs an API key) |

3. **Create credentials** (https://console.cloud.google.com/apis/credentials), one of:
   - **OAuth client ID, type "Desktop app"** (configure the OAuth consent screen first).
     Download the JSON to a path outside your repository, for example
     `~/.config/omnirank/client.json`, then
     `omnirank connect gsc login --client-file ~/.config/omnirank/client.json`
     (add `--write-scope` only if you will submit or delete sitemaps). A "Web application"
     client is refused: it needs a registered redirect URL.
   - **A service account.** Download its key JSON outside the repository, add the service
     account's e-mail address as a user on the Search Console property (Settings > Users
     and permissions), install the optional `cryptography` package
     (`pip install cryptography`) and set
     `export GOOGLE_APPLICATION_CREDENTIALS=/path/outside/the/repo/key.json`.
   - **Application Default Credentials** from gcloud (an `authorized_user` file), for example
     `gcloud auth application-default login --client-id-file=CLIENT.json
     --scopes=https://www.googleapis.com/auth/webmasters.readonly`, with
     `GOOGLE_APPLICATION_CREDENTIALS` pointing at the file it writes. UNVERIFIED: the gcloud
     flags are as gcloud documents them and were not run from here.
4. **Never put credential files inside the project.** OmniRank refuses a credential file,
   OAuth client file or token cache that resolves inside `--root`, and refuses a token cache
   inside any git work tree.
5. **Check:** `omnirank doctor`.

## Scopes used

From [authorizing](https://developers.google.com/webmaster-tools/v1/how-tos/authorizing)
and the Site Verification [getToken](https://developers.google.com/site-verification/v1/webResource/getToken)
reference, checked 2026-11-29:

| Scope | Used for |
|---|---|
| `https://www.googleapis.com/auth/webmasters.readonly` | every read (default login) |
| `https://www.googleapis.com/auth/webmasters` | sitemap submit and delete (`--write-scope`) |
| `https://www.googleapis.com/auth/siteverification.verify_only` | `verify-token` (`--verification-scope`) |

Least scope: log in with only what you need. Logging in again replaces the saved login.

## Manual smoke test (NOT RUN)

Not run from this repository. After the steps above, `omnirank doctor` should show the
credential source as `present` and `connector gsc (Search Console API)  ok`. If it reports
"the Search Console API is not enabled in the credential's Google Cloud project", enable it
in step 2 for the project that owns the credential, wait a few minutes, and run `doctor`
again.
