"""`omnirank doctor`: environment, configuration and connector health. Never prints a secret.

Every check reports one status:

* ``ok`` / ``present`` / ``absent`` (informational),
* ``not checked`` with the reason (no credentials, ``--offline``, no config file),
* ``problem`` -- something needs fixing (exit 1).

Network calls happen only when a connector has credentials and ``--offline`` is not set,
and only the cheapest read endpoint is called (Search Console: ``sites.list``).
"""
from __future__ import annotations

import sys
from collections.abc import Callable
from importlib import metadata
from pathlib import Path

from ..config import ConfigError, load_config
from . import google_auth
from .constants import SCOPE_GSC_READONLY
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


def gitignore_check(root: Path) -> dict:
    gi = root / ".gitignore"
    lines = gi.read_text(encoding="utf-8", errors="replace").splitlines() if gi.exists() else []
    if any(line.strip() in (".omnirank", ".omnirank/", "/.omnirank", "/.omnirank/")
           for line in lines):
        return _check(".omnirank ignored by git", "ok", str(gi))
    return _check(".omnirank ignored by git", "problem",
                  "add `.omnirank/` to .gitignore: connector logs and quota counts live there "
                  "(they hold no secrets, but are per-machine)")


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
        api = (api_factory or (lambda tok: ApiClient(tok, max_retries=2)))(source.token)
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


def run(root: str | Path, *, config_path: str | None = None, offline: bool = False,
        api_factory=None) -> dict:
    root = Path(root)
    checks = environment_checks()
    checks.append(config_check(root, config_path))
    checks.append(gitignore_check(root))
    creds, have = credential_checks(root)
    checks.extend(creds)
    checks.append(gsc_check(root, offline=offline, have_credentials=have,
                            api_factory=api_factory))
    problems = sum(1 for c in checks if c["status"] == "problem")
    return {"checks": checks, "problems": problems}


def format_text(result: dict, version: str) -> str:
    lines = [f"OmniRank {version} — doctor"]
    width = max(len(c["check"]) for c in result["checks"])
    for c in result["checks"]:
        detail = f"  {c['detail']}" if c["detail"] else ""
        lines.append(f"  {c['check']:<{width}}  {c['status']}{detail}")
    lines.append("")
    lines.append(f"  {result['problems']} problem(s). Secrets are never printed: only where a "
                 "credential comes from.")
    return redact("\n".join(lines))
