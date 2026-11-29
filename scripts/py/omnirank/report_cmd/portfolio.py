"""`omnirank portfolio`: roll up many sites into one table. Local only, no hosted dashboard.

Two sources:

* a config file listing sites (name, url, optional root/config/policy). The sites are swept
  one after another (never in parallel) under caps: at most ``MAX_SITES`` sites, a total
  wall-clock budget, and a sample-size ceiling. Each site's last result is kept under
  ``<state root>/.omnirank/portfolio/`` so the next run can say which sites regressed;
* a directory whose sub-directories each hold sweep reports (offline, nothing fetched).

One site failing is recorded and the roll-up continues; a site that was not reached because
a cap was hit is reported as ``skipped``, never as passing.
"""
from __future__ import annotations

import ipaddress
import json
import re
import socket
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from ..connect.secrets import redact
from . import delta as deltamod
from . import files, model
from .model import clean
from .render import csv_cell

MAX_SITES = 50
DEFAULT_MAX_SITES = 25
DEFAULT_MAX_SECONDS = 1800.0
DEFAULT_SAMPLE_SIZE = 100
MAX_SAMPLE_SIZE = 200
MAX_CONFIG_BYTES = 1_000_000
SCHEMA = "omnirank.portfolio/1"
LAYER_ORDER = ("seo", "aeo", "geo", "offsite", "smm", "perf", "security")
_URL = re.compile(r"https?://[A-Za-z0-9.-]{1,253}(:[0-9]{1,5})?(/[^\s\x00-\x1f\x7f]{0,2000})?")


class PortfolioError(Exception):
    pass


@dataclass(frozen=True)
class Site:
    name: str
    url: str
    root: str | None = None
    config: str | None = None
    fail_on: tuple[str, ...] = ()
    allow_private: bool = False


@dataclass(frozen=True)
class PortfolioConfig:
    sites: tuple[Site, ...]
    base_dir: Path


def _text(value: object, what: str, limit: int) -> str:
    if not isinstance(value, str) or not value or len(value) > limit or clean(value) != value:
        raise PortfolioError(f"{what} must be 1 to {limit} printable characters")
    return value


PRIVATE_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home", ".corp",
                    ".intranet", ".private")
PRIVATE_NAMES = frozenset({"localhost", "metadata", "metadata.google.internal"})
_SHARED = ipaddress.ip_network("100.64.0.0/10")


def private_host_reason(url: str) -> str | None:
    """Why ``url`` points at this machine or a private network, or None. Literal checks only
    (no DNS lookup): host names, IP literals including decimal/hex/short forms."""
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    if host in PRIVATE_NAMES or host.endswith(PRIVATE_SUFFIXES):
        return f"host {host!r} is a local or internal name"
    try:
        ip = ipaddress.ip_address(socket.inet_ntoa(socket.inet_aton(host)))
    except (OSError, ValueError):
        return None
    if (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
            or ip.is_unspecified or ip.is_multicast or ip in _SHARED):
        return f"host {host!r} is a private, loopback, link-local or reserved address"
    return None


def load_config(path: str | Path) -> PortfolioConfig:
    p = Path(path)
    try:
        if p.stat().st_size > MAX_CONFIG_BYTES:
            raise PortfolioError(f"{clean(p, 200)} is larger than {MAX_CONFIG_BYTES} bytes")
        raw = json.loads(p.read_text(encoding="utf-8"))
    except PortfolioError:
        raise
    except (OSError, ValueError) as exc:
        raise PortfolioError(f"cannot read portfolio config {clean(p, 200)}: "
                             f"{clean(exc, 200)}") from None
    sites_raw = raw.get("sites") if isinstance(raw, dict) else None
    if not isinstance(sites_raw, list) or not sites_raw:
        raise PortfolioError('portfolio config needs a non-empty "sites" list')
    if len(sites_raw) > MAX_SITES:
        raise PortfolioError(f"portfolio config lists more sites than allowed: at most "
                             f"{MAX_SITES}")
    base = p.resolve().parent
    seen: set[str] = set()
    sites = []
    for item in sites_raw:
        if not isinstance(item, dict):
            raise PortfolioError("each site must be an object with name and url")
        name = _text(item.get("name"), "site name", 80)
        if name in seen:
            raise PortfolioError(f"duplicate site name {clean(name, 80)!r}")
        seen.add(name)
        url = item.get("url")
        if not isinstance(url, str) or not _URL.fullmatch(url) or "@" in url.split("/")[2]:
            raise PortfolioError(f"site {clean(name, 80)!r}: url must be http(s)://host[/path] "
                                 "without credentials")
        allow_private = item.get("allowPrivate", False)
        if not isinstance(allow_private, bool):
            raise PortfolioError(f"site {clean(name, 80)!r}: allowPrivate must be true or false")
        why = None if allow_private else private_host_reason(url)
        if why:
            raise PortfolioError(
                f"site {clean(name, 80)!r}: {why}. Set \"allowPrivate\": true on that site "
                "only if you really mean to sweep a local or internal host")
        cfg = item.get("config")
        if cfg is not None:
            cfg = _text(cfg, "site config path", 300)
            target = (base / cfg).resolve()
            if Path(cfg).is_absolute() or not target.is_relative_to(base):
                raise PortfolioError(f"site {clean(name, 80)!r}: config must be a relative "
                                     "path inside the portfolio directory")
        root = item.get("root")
        if root is not None:
            root = _text(root, "site root", 300)
        fail_on: tuple[str, ...] = ()
        policy = item.get("policy")
        if policy is not None:
            gates = policy.get("failOn") if isinstance(policy, dict) else None
            if not isinstance(gates, list) or not all(
                    isinstance(g, str) and 0 < len(g) <= 80 for g in gates):
                raise PortfolioError(f"site {clean(name, 80)!r}: policy.failOn must be a "
                                     "list of gate ids")
            fail_on = tuple(gates)
        sites.append(Site(name, url, root, cfg, fail_on, allow_private))
    return PortfolioConfig(tuple(sites), base)


def _slug(name: str, index: int) -> str:
    return f"{index:02d}-" + (re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or "site")


def _check_resolved_url(site: Site, url: str) -> None:
    """The URL actually swept (a per-site config's ``site.url`` can differ from the
    portfolio entry's ``url``) gets the same literal private-host check."""
    why = None if site.allow_private else private_host_reason(url)
    if why:
        raise PortfolioError(
            f"site {clean(site.name, 80)!r}: the swept url {clean(url, 200)!r}: {why}. Set "
            "\"allowPrivate\": true on that site only if you really mean to sweep a local "
            "or internal host")


def default_sweep(site: Site, *, base_dir: Path, sample_size: int = DEFAULT_SAMPLE_SIZE,
                  resolver: Callable[[str], list[str]] | None = None,
                  transport_factory: Callable[..., object] | None = None,
                  **_: object) -> dict:
    """The real sweep (network). Tests inject their own sweep, or a resolver and a
    transport factory. Every request (start page, sitemap and child-sitemap hops, page
    fetches) goes through the shared egress guard: DNS answers and the connected address
    must be public unless the site opted in with ``allowPrivate``."""
    from .. import netguard
    from ..audit import audit_site, default_config
    from ..config import Config
    from ..config import load_config as load_site_config
    from ..fetch import make_client
    if site.config:
        config = load_site_config(base_dir / site.config)
    else:
        config = default_config(site.url.rstrip("/"))
    _check_resolved_url(site, config.site_url)
    raw = json.loads(json.dumps(config.raw))
    audit = raw.setdefault("audit", {})
    audit["sampleSize"] = min(audit.get("sampleSize", sample_size), sample_size,
                              MAX_SAMPLE_SIZE)
    policy = netguard.EgressPolicy(allow_private=site.allow_private, resolver=resolver)
    factory = transport_factory or netguard.GuardedTransport
    with make_client(transport=factory(policy)) as client:
        return model.validate(audit_site(Config(raw), client).to_dict())


def _row(site: Site, status: str, error: str = "") -> dict:
    return {"name": clean(site.name, 80), "url": clean(site.url, 300),
            "root": clean(site.root, 300) if site.root else None, "status": status,
            "score": {}, "errors": 0, "warnings": 0, "regressions": 0, "baseline": False,
            "policy_failed": False, "error": clean(error, 300)}


def _fill(row: dict, current: dict, previous: dict | None, fail_on: tuple[str, ...],
          min_drop: int = 1) -> dict:
    d = deltamod.compute(previous, current, min_drop)
    row["score"] = dict(current["score"])
    row["errors"] = sum(f["severity"] == "error" for f in current["findings"])
    row["warnings"] = sum(f["severity"] == "warning" for f in current["findings"])
    row["regressions"] = len(d.regressions)
    row["baseline"] = previous is None
    row["policy_failed"] = any(f["gate"] in fail_on and f["severity"] == "error"
                               for f in current["findings"])
    row["status"] = "regression" if previous is not None and d.has_regression else "ok"
    return row


def _history_rel(site_index: int, site: Site) -> str:
    return f".omnirank/portfolio/{_slug(site.name, site_index)}.json"


def _load_previous(state_root: Path, rel: str) -> dict | None:
    path = state_root / rel
    if path.is_symlink() or not path.is_file():
        return None
    try:
        return model.load_report(path)
    except model.ReportError:
        return None


def run_sweeps(config: PortfolioConfig, *, sweep: Callable[..., dict] | None = None,
               state_root: str | Path | None = None, max_sites: int = DEFAULT_MAX_SITES,
               max_seconds: float = DEFAULT_MAX_SECONDS,
               sample_size: int = DEFAULT_SAMPLE_SIZE, min_drop: int = 1,
               monotonic: Callable[[], float] = time.monotonic) -> list[dict]:
    sweep = sweep or default_sweep
    root = Path(state_root) if state_root is not None else config.base_dir
    sample_size = max(1, min(sample_size, MAX_SAMPLE_SIZE))
    started = monotonic()
    rows = []
    for index, site in enumerate(config.sites):
        if index >= max_sites:
            rows.append(_row(site, "skipped", f"beyond the --max-sites cap of {max_sites}"))
            continue
        if monotonic() - started > max_seconds:
            rows.append(_row(site, "skipped", f"total time budget of {max_seconds:.0f}s used up"))
            continue
        rel = _history_rel(index, site)
        try:
            current = sweep(site, base_dir=config.base_dir, sample_size=sample_size)
            previous = _load_previous(root, rel)
            row = _fill(_row(site, "ok"), current, previous, site.fail_on, min_drop)
            files.write_text(root, rel, json.dumps(model.to_raw(current)))
        except Exception as exc:  # noqa: BLE001 - one site must not stop the roll-up
            rows.append(_row(site, "error", redact(exc)))
            continue
        rows.append(row)
    return rows


def from_directory(directory: str | Path, *, max_sites: int = DEFAULT_MAX_SITES,
                   min_drop: int = 1) -> list[dict]:
    base = Path(directory)
    if not base.is_dir():
        raise PortfolioError(f"{clean(base, 300)} is not a directory")
    rows = []
    try:
        subs = sorted(p for p in base.iterdir()
                      if p.is_dir() and not p.is_symlink() and not p.name.startswith("."))
    except OSError as exc:
        raise PortfolioError(f"cannot list {clean(base, 300)}: {clean(exc, 100)}") from None
    for index, sub in enumerate(subs):
        site = Site(clean(sub.name, 80), clean(sub.name, 80))
        if index >= max_sites:
            rows.append(_row(site, "skipped", f"beyond the --max-sites cap of {max_sites}"))
            continue
        try:
            info = model.load_pair_info(sub, None)
        except model.ReportError as exc:
            rows.append(_row(site, "skipped", str(exc)))
            continue
        except (RecursionError, MemoryError, OSError, ValueError, KeyError, TypeError) as exc:
            rows.append(_row(site, "error", f"could not read reports: {clean(exc, 150)}"))
            continue
        if info.newest_broken:
            rows.append(_row(site, "error", "; ".join(info.warnings())))
            continue
        row = _fill(_row(site, "ok"), info.current, info.previous, (), min_drop)
        row["url"] = clean(info.current["site"], 300)
        rows.append(row)
    return rows


# ---- output ------------------------------------------------------------------------

def _layers(rows: list[dict]) -> list[str]:
    present = {k for r in rows for k in r["score"] if k != "overall"}
    ordered = [layer for layer in LAYER_ORDER if layer in present]
    return ordered + sorted(present - set(LAYER_ORDER))


def to_table(rows: list[dict]) -> str:
    layers = _layers(rows)
    header = ["SITE", "OVERALL", *[layer.upper() for layer in layers], "NEW REGR", "STATUS"]
    body = []
    for r in rows:
        score = r["score"]
        body.append([clean(r["name"], 30), str(score.get("overall", "-")),
                     *[str(score.get(layer, "-")) for layer in layers],
                     str(r["regressions"]) if r["status"] in ("ok", "regression") else "-",
                     r["status"] + (" (policy)" if r["policy_failed"] else "")])
    widths = [max(len(row[i]) for row in [header, *body]) for i in range(len(header))]
    lines = ["  ".join(c.ljust(widths[i]) for i, c in enumerate(row)).rstrip()
             for row in [header, *body]]
    notes = [f"  {clean(r['name'], 30)}: {r['status']}: {clean(r['error'], 200)}"
             for r in rows if r["error"]]
    baseline = [r["name"] for r in rows if r["baseline"] and r["status"] == "ok"]
    if baseline:
        notes.append("  No previous result for: " + ", ".join(clean(b, 30) for b in baseline)
                     + " (first run, regressions cannot be computed).")
    return "\n".join([*lines, *notes]) + "\n"


def to_json(rows: list[dict]) -> str:
    return json.dumps({"schema": SCHEMA, "sites": rows}, indent=2, ensure_ascii=False) + "\n"


def to_csv(rows: list[dict]) -> str:
    import csv
    import io
    layers = _layers(rows)
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["site", "url", "status", "overall", *layers, "errors", "warnings",
                "new_regressions", "policy_failed", "error"])
    for r in rows:
        s = r["score"]
        w.writerow([csv_cell(r["name"]), csv_cell(r["url"]), r["status"],
                    s.get("overall", ""), *[s.get(layer, "") for layer in layers],
                    r["errors"], r["warnings"], r["regressions"], r["policy_failed"],
                    csv_cell(r["error"])])
    return buf.getvalue()
