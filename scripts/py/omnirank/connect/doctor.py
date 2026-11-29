"""`omnirank doctor`: environment, configuration and connector health. Never prints a secret.

Every check reports one status:

* ``ok`` / ``present`` / ``absent`` (informational),
* ``not checked`` with the reason (no credentials, ``--offline``, no config file),
* ``problem`` -- something needs fixing (exit 1).

Network calls happen only when a connector has credentials and ``--offline`` is not set,
and only the cheapest read endpoint is called (Search Console: ``sites.list``; Bing:
``GetUserSites``). GA4 is not called (it needs a property ID); IndexNow has no credential.
The Yandex token is checked for presence only (no call, never its value); Naver has no
credential and no API. The four `track ai` LLM keys (Gemini, Anthropic, OpenAI, Perplexity)
are checked for presence only: no call is made, because every call to them costs money.
"""
from __future__ import annotations

import os
import sys
from collections.abc import Callable
from importlib import metadata
from pathlib import Path

from ..config import ConfigError, load_config
from ..track.constants import ENGINE_LABELS as TRACK_LABELS
from ..track.constants import ENV_KEYS as TRACK_ENV_KEYS
from . import bing, google_auth, yandex
from .confirm import ConfirmError, WriteAction
from .constants import GOOGLE_API_HOSTS, SCOPE_GA4_READONLY, SCOPE_GSC_READONLY
from .gsc import GscClient, GscError
from .http import ApiClient, ApiError
from .secrets import redact

REQUIRED = (("httpx", "httpx"), ("beautifulsoup4", "bs4"), ("lxml", "lxml"),
            ("jsonschema", "jsonschema"))
DISABLED_MARKERS = ("SERVICE_DISABLED", "accessNotConfigured", "has not been used in project",
                    "it is disabled")


def _check(name: str, status: str, detail: str = "") -> dict:
    return {"check": name, "status": status, "detail": redact(detail)}


def _version(dist: str) -> str | None:
    try:
        return metadata.version(dist)
    except metadata.PackageNotFoundError:
        return None


def environment_checks() -> list[dict]:
    out = []
    v = sys.version_info
    out.append(_check("python", "ok" if v >= (3, 11) else "problem",
                      f"{v.major}.{v.minor}.{v.micro}" + ("" if v >= (3, 11) else
                                                          " (OmniRank needs 3.11+)")))
    for dist, _module in REQUIRED:
        found = _version(dist)
        out.append(_check(f"dependency {dist}", "ok" if found else "problem",
                          found or "not installed"))
    crypto = _version("cryptography")
    out.append(_check("optional cryptography", "present" if crypto else "absent",
                      (crypto or "not installed") + " (needed only for service-account auth)"))
    return out


def config_check(root: Path, config_path: str | None) -> dict:
    path = Path(config_path) if config_path else root / "omnirank.config.json"
    if not path.exists():
        if config_path:
            return _check("config", "problem", f"{path} does not exist")
        return _check("config", "not checked", f"no {path.name} in {root}")
    try:
        load_config(path)
    except ConfigError as exc:
        return _check("config", "problem", f"{path}: {exc}")
    return _check("config", "ok", str(path))


GITIGNORE_ENTRY = ".omnirank/"
_ENTRY_FORMS = (".omnirank", ".omnirank/", "/.omnirank", "/.omnirank/")


def gitignore_has_entry(root: Path) -> bool:
    gi = root / ".gitignore"
    if not gi.is_file():
        return False
    lines = gi.read_text(encoding="utf-8", errors="replace").splitlines()
    return any(line.strip() in _ENTRY_FORMS for line in lines)


def gitignore_check(root: Path) -> dict:
    """A problem only in a git repository whose .gitignore lacks the entry; a warning when
    the project is not a git repository or has no .gitignore (nothing would be committed by
    accident there, or the owner has not set ignores up at all)."""
    name = ".omnirank ignored by git"
    gi = root / ".gitignore"
    if gitignore_has_entry(root):
        return _check(name, "ok", str(gi))
    hint = ("add `.omnirank/` to .gitignore (or run `omnirank doctor --fix-gitignore`): "
            "connector logs and quota counts live there; they hold no secrets but are "
            "per-machine")
    if google_auth._git_work_tree(root) is None:
        return _check(name, "warning", "not a git repository; " + hint)
    if not gi.exists():
        return _check(name, "warning", "no .gitignore; " + hint)
    return _check(name, "problem", hint)


def gitignore_fix_action(root: Path) -> tuple[WriteAction, bytes]:
    gi = root / ".gitignore"
    if gi.is_symlink():
        raise ConfirmError(f"{gi} is a symlink; refusing to append through it")
    data = gi.read_bytes() if gi.exists() else b""
    newline = b"\r\n" if b"\r\n" in data else b"\n"
    prefix = newline if data and not data.endswith(b"\n") else b""
    addition = prefix + GITIGNORE_ENTRY.encode() + newline
    action = WriteAction(
        connector="doctor", action="gitignore.append", method="APPEND", url=str(gi),
        summary=(f"Append the line {GITIGNORE_ENTRY} to {gi}"
                 + ("" if gi.exists() else " (creates the file)")),
        body={"append": addition.decode()})
    return action, addition


def append_gitignore(root: Path, addition: bytes) -> dict:
    gi = root / ".gitignore"
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(gi, flags, 0o644)
    try:
        os.write(fd, addition)
    finally:
        os.close(fd)
    return {}


def credential_checks(root: Path) -> tuple[list[dict], bool]:
    out, any_present = [], False
    for item in google_auth.describe_credentials(root):
        present = item.get("present")
        any_present = any_present or (present and item["source"] != "keychain"
                                      and "problem" not in item)
        detail = ", ".join(str(v) if k == "detail" else f"{k}: {v}"
                           for k, v in item.items() if k not in ("source", "present", "problem"))
        if "problem" in item:
            out.append(_check(f"credential {item['source']}", "problem",
                              f"{item['problem']}" + (f" ({detail})" if detail else "")))
        else:
            out.append(_check(f"credential {item['source']}",
                              "present" if present else "absent", detail))
    if google_auth.secrets.keychain_enabled():
        any_present = True
    return out, any_present


def gsc_check(root: Path, *, offline: bool, have_credentials: bool,
              api_factory: Callable[[Callable[[], str]], ApiClient] | None = None) -> dict:
    name = "connector gsc (Search Console API)"
    if not have_credentials:
        return _check(name, "not checked", "no credentials")
    if offline:
        return _check(name, "not checked", "--offline")
    try:
        source = google_auth.resolve_token_source([SCOPE_GSC_READONLY], project_root=root)
        api = (api_factory or (lambda tok: ApiClient(
            tok, max_retries=2, allowed_hosts=GOOGLE_API_HOSTS)))(source.token)
        sites = GscClient(api).list_sites()
    except google_auth.NoCredentials:
        return _check(name, "not checked", "no credentials")
    except ApiError as exc:
        text = str(exc)
        if any(m in text for m in DISABLED_MARKERS):
            return _check(name, "problem", "the Search Console API is not enabled in the "
                          f"credential's Google Cloud project: {text}")
        return _check(name, "problem", text)
    except (google_auth.AuthError, GscError) as exc:
        return _check(name, "problem", str(exc))
    return _check(name, "ok", f"enabled and reachable via {source.name}; {len(sites)} "
                  "propert(y/ies) visible to this credential (sites.list)")


ENV_INDEXNOW_KEY = "OMNIRANK_INDEXNOW_KEY"


def other_credential_checks() -> list[dict]:
    """Presence only: the values are never read into the report."""
    out = []
    for var, what in ((bing.ENV_BING_KEY, "Bing Webmaster API key"),
                      (ENV_INDEXNOW_KEY, "IndexNow key (public by design)"),
                      (yandex.ENV_YANDEX_TOKEN, "Yandex Webmaster OAuth token"),
                      *((var, f"{TRACK_LABELS[e]} API key for `track ai` (spends money)")
                        for e, var in TRACK_ENV_KEYS.items())):
        present = bool(os.environ.get(var, "").strip())
        out.append(_check(f"credential env:{var}", "present" if present else "absent",
                          f"{what}; value not shown"))
    return out


def ga4_check(root: Path, *, have_credentials: bool) -> dict:
    name = "connector ga4 (Analytics Data/Admin API)"
    if not have_credentials:
        return _check(name, "not checked", "no credentials")
    cache = google_auth.TokenCache(project_root=root)
    try:
        data = cache.load() if cache.path.exists() else None
    except google_auth.AuthError as exc:
        return _check(name, "problem", str(exc))
    scopes = data.get("scopes") if isinstance(data, dict) else None
    if isinstance(scopes, list) and SCOPE_GA4_READONLY not in scopes and not (
            os.environ.get("OMNIRANK_GOOGLE_ACCESS_TOKEN", "").strip()
            or os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "").strip()):
        return _check(name, "not checked", "the saved login lacks analytics.readonly; run "
                      "`omnirank connect ga4 login --client-file PATH`")
    return _check(name, "not checked", "no API call (every GA4 read needs a property ID); "
                  "try `omnirank connect ga4 streams --property ID`")


def bing_check(*, offline: bool, client_factory=None) -> dict:
    name = "connector bing (Bing Webmaster API)"
    if not os.environ.get(bing.ENV_BING_KEY, "").strip():
        return _check(name, "not checked", "no credentials")
    if offline:
        return _check(name, "not checked", "--offline")
    try:
        key = bing.api_key_from_env()
        client = (client_factory or (lambda k: bing.make_client(k, max_retries=2)))(key)
        sites = client.sites()
    except (ApiError, bing.BingError) as exc:
        return _check(name, "problem", str(exc))
    return _check(name, "ok", f"the API key works; {len(sites)} site(s) visible "
                  "(GetUserSites)")


def indexnow_check() -> dict:
    present = bool(os.environ.get(ENV_INDEXNOW_KEY, "").strip())
    return _check("connector indexnow", "not checked",
                  "no credential needed (the key is public); "
                  + ("key set in the environment" if present else
                     f"no key in {ENV_INDEXNOW_KEY}: `omnirank connect indexnow key` makes one"))


def run(root: str | Path, *, config_path: str | None = None, offline: bool = False,
        api_factory=None, bing_factory=None) -> dict:
    root = Path(root)
    checks = environment_checks()
    checks.append(config_check(root, config_path))
    checks.append(gitignore_check(root))
    creds, have = credential_checks(root)
    checks.extend(creds)
    checks.extend(other_credential_checks())
    checks.append(gsc_check(root, offline=offline, have_credentials=have,
                            api_factory=api_factory))
    checks.append(ga4_check(root, have_credentials=have))
    checks.append(bing_check(offline=offline, client_factory=bing_factory))
    checks.append(indexnow_check())
    problems = sum(1 for c in checks if c["status"] == "problem")
    return {"checks": checks, "problems": problems}


def format_text(result: dict, version: str) -> str:
    lines = [f"OmniRank {version} — doctor"]
    warnings = sum(1 for c in result["checks"] if c["status"] == "warning")
    width = max(len(c["check"]) for c in result["checks"])
    for c in result["checks"]:
        detail = f"  {c['detail']}" if c["detail"] else ""
        lines.append(f"  {c['check']:<{width}}  {c['status']}{detail}")
    lines.append("")
    lines.append(f"  {result['problems']} problem(s), {warnings} warning(s). Secrets are never printed: only where a "
                 "credential comes from.")
    return redact("\n".join(lines))
