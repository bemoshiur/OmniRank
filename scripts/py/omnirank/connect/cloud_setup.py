"""Guided Google Cloud project setup (spec 10.2). Prints steps; changes nothing anywhere."""
from __future__ import annotations

from .constants import CHECKED_ON, CLOUD_APIS, CLOUD_CONSOLE, CLOUD_CREDENTIALS_PAGE


def steps() -> str:
    lines = [
        ("Google Cloud setup for OmniRank connectors (prints only; OmniRank changes nothing in "
         "your Google Cloud project)."),
        (f"API names and links were read from Google's documentation on {CHECKED_ON}; "
         "they can change. Entries marked UNVERIFIED in docs/connect/google-cloud.md were not "
         "confirmed on an official page."),
        "",
        f"1. Create or select a project: {CLOUD_CONSOLE}",
        "2. Enable the APIs you will use (APIs & Services > Library):",
    ]
    for name, service, source in CLOUD_APIS:
        lines.append(f"     - {name} ({service})")
        lines.append(f"       {CLOUD_CONSOLE}apis/library/{service}   [source: {source}]")
    lines += [
        ("   Only the Search Console API is used by an OmniRank command in this release; the "
         "others are for connectors that are planned, not built."),
        f"3. Create credentials ({CLOUD_CREDENTIALS_PAGE}), ONE of:",
        ("   a. OAuth client ID, application type 'Desktop app' (configure the OAuth consent "
         "screen first). Download its JSON to a path OUTSIDE your repository, for example "
         "~/.config/omnirank/client.json, then run:"),
        "        omnirank connect gsc login --client-file ~/.config/omnirank/client.json",
        "      Add --write-scope only if you will submit or delete sitemaps.",
        ("   b. A service account. Download its JSON key OUTSIDE your repository, add the "
         "service account's e-mail as a user on the Search Console property (Settings > Users "
         "and permissions), install the optional `cryptography` package, and set:"),
        "        export GOOGLE_APPLICATION_CREDENTIALS=/path/outside/the/repo/key.json",
        "   c. Application Default Credentials from gcloud (an authorized_user file):",
        "        gcloud auth application-default login --client-id-file=CLIENT.json \\",
        "          --scopes=https://www.googleapis.com/auth/webmasters.readonly",
        ("      and point GOOGLE_APPLICATION_CREDENTIALS at the file it prints (UNVERIFIED: "
         "flags as documented by gcloud; not run from here)."),
        ("4. Never put credential files inside the project. OmniRank refuses credential files "
         "and token caches inside the project tree."),
        "5. Check everything: omnirank doctor",
    ]
    return "\n".join(lines)
