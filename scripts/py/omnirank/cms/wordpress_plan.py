"""PLAN: turn `sweep` findings (and, optionally, a human-authored edits file) into proposed
WordPress SEO-field changes. Reads only; never writes to WordPress.

* A finding is planned only when its fix tier is mechanical AND the apply applicability
  gate (``applicability.compute_applicability``) says ``safe`` for an exact one-route match:
  the finding's URL must equal exactly one published post/page ``link``. Today that means
  ``seo.canonical.missing`` (field empty -> the item's own permalink) and
  ``seo.canonical.relative`` (a relative self-reference -> its absolute permalink). Every
  other finding is listed as skipped with its reason; drafted/advisory content (titles,
  descriptions) is never invented.
* A human-authored edits file (``--edits``) may set title, description or canonical to a
  value the human wrote; values are validated (length, control characters, canonical on the
  site over https). Robots/noindex and schema are never written.
* A change is planned only for the single detected SEO plugin, only for a field the site
  exposes for REST writes, and records the current value and its SHA-256 so ``apply`` can
  refuse if anyone changed it in between.
"""
from __future__ import annotations

import json
from urllib.parse import urljoin

from .. import clock
from ..applicability import compute_applicability
from ..registry import REGISTRY, tier_for
from .wordpress import (
    _UNSAFE_TEXT,
    FIELDS,
    MAX_FIELD_CHARS,
    PLUGINS,
    POST_TYPES,
    REGISTER_HINT,
    STAGING_NOTE,
    Plugin,
    Site,
    WpClient,
    WpError,
    _is_id,
    clean_item,
    current_value,
    detect_plugins,
    link_on_site,
    norm_link,
    safe,
    value_hash,
    writable,
)

PLAN_KIND = "omnirank-cms-wordpress-plan"
PLAN_VERSION = 1
MAX_FINDINGS = 200_000
MAX_EDITS = 1_000
CANONICAL_FIXES = ("seo.canonical.missing", "seo.canonical.relative")


def validate_value(field: str, value: object, site: Site) -> str | None:
    """None when ``value`` may be written to ``field``, else the reason."""
    if field not in FIELDS:
        return f"{field!r} is not a field OmniRank writes (only {', '.join(FIELDS)})"
    if not isinstance(value, str):
        return f"the {field} value must be a string"
    if len(value) > MAX_FIELD_CHARS[field]:
        return f"the {field} value is longer than {MAX_FIELD_CHARS[field]} characters"
    if _UNSAFE_TEXT.search(value):
        return f"the {field} value contains a control character or bidi override"
    if field == "canonical" and value and not link_on_site(site, value):
        return f"a canonical must be an https URL on {site.host}"
    return None


def _field_refusal(plugin: Plugin, field: str, item: dict) -> str | None:
    key = plugin.keys.get(field)
    if key is None:
        return (f"{plugin.label}'s REST API documents only "
                f"{', '.join(f for f, k in plugin.keys.items() if k)}; its {field} is never "
                "written (AIOSEO canonical is not documented)")
    if field not in writable(item, plugin):
        return (f"not writable via REST on this site: {key} is not exposed in the item's "
                f"REST `{plugin.transport}` object; to allow it, {REGISTER_HINT}")
    return None


def _skip(skipped: list, reason: str, **ctx) -> None:
    skipped.append({**ctx, "reason": reason})


def build_plan(client: WpClient, report: dict, *, edits: dict | None = None,
               types=POST_TYPES, max_items: int = 1000) -> dict:
    site = client.site
    findings = report.get("findings") if isinstance(report, dict) else None
    if not isinstance(findings, list) or len(findings) > MAX_FINDINGS:
        raise WpError("the sweep report has no usable `findings` list")
    edit_rows: list = []
    if edits is not None:
        edit_rows = edits.get("edits") if isinstance(edits, dict) else None
        if not isinstance(edit_rows, list) or len(edit_rows) > MAX_EDITS:
            raise WpError(f"the edits file must be {{\"edits\": [...]}} with at most "
                          f"{MAX_EDITS} entries")

    index = client.index()
    by_link: dict[str, list[tuple[str, dict]]] = {}
    by_id: dict[tuple[str, int], dict] = {}
    listed: list[dict] = []
    for ptype in types:
        rows, _ = client.list_items(ptype, max_items)
        for row in rows:
            item, why = clean_item(row, site, ptype)
            if item is None:
                continue
            listed.append(item)
            by_link.setdefault(norm_link(item["link"]), []).append((ptype, item))
            by_id[(ptype, item["id"])] = item
    plugins = detect_plugins(index, listed)
    plugin = PLUGINS[plugins[0]] if len(plugins) == 1 else None

    changes: list[dict] = []
    skipped: list[dict] = []
    seen: set[tuple[str, int, str]] = set()
    fetched: dict[tuple[str, int], dict] = {}

    def target_by_url(url: object, ctx: dict) -> tuple[str, dict] | None:
        if not isinstance(url, str) or not link_on_site(site, url):
            _skip(skipped, f"the URL is not an https URL on {site.host}", **ctx)
            return None
        matches = by_link.get(norm_link(url), [])
        if not matches:
            _skip(skipped, "no published post or page in the listing has this exact link "
                           "(check --type and --max-items)", **ctx)
            return None
        if len(matches) > 1:
            _skip(skipped, f"{len(matches)} items share this link; ambiguous, not guessed",
                  **ctx)
            return None
        return matches[0]

    def edit_item(ptype: str, item: dict) -> dict:
        key = (ptype, item["id"])
        if key not in fetched:
            fetched[key] = client.get_item(ptype, item["id"])
        return fetched[key]

    def propose(ptype: str, item: dict, field: str, after: str, source: str, ctx: dict,
                check=None) -> None:
        if plugin is None:
            _skip(skipped, f"needs exactly one SEO plugin on the site (detected: "
                           f"{', '.join(plugins) or 'none'})", **ctx)
            return
        live = edit_item(ptype, item)
        refusal = _field_refusal(plugin, field, live)
        if refusal:
            _skip(skipped, refusal, **ctx)
            return
        before = current_value(live, plugin, field)
        if before is None:
            _skip(skipped, f"the current {field} value is not a readable string", **ctx)
            return
        if check is not None:
            why, after = check(before)
            if why:
                _skip(skipped, why, **ctx)
                return
        why = validate_value(field, after, site)
        if why:
            _skip(skipped, why, **ctx)
            return
        if before == after:
            _skip(skipped, "already has this value; nothing to change", **ctx)
            return
        if (ptype, item["id"], field) in seen:
            _skip(skipped, "a change to this field is already planned; duplicate dropped",
                  **ctx)
            return
        seen.add((ptype, item["id"], field))
        changes.append({"type": ptype, "id": item["id"], "link": item["link"], "field": field,
                        "transport": plugin.transport, "key": plugin.keys[field],
                        "before": before, "beforeSha256": value_hash(before), "after": after,
                        "source": source})

    for f in findings:
        if not isinstance(f, dict) or not isinstance(f.get("id"), str):
            _skip(skipped, "a finding entry is not an object with an id")
            continue
        fid = f["id"][:200]
        ctx = {"source": fid, "url": f.get("url") if isinstance(f.get("url"), str) else None}
        if fid not in REGISTRY:
            _skip(skipped, "unknown finding id; not written", **ctx)
            continue
        tier = tier_for(fid)
        if tier != "mechanical":
            _skip(skipped, f"{fid} is {tier}-tier: OmniRank does not write it unattended "
                           "(see `omnirank prescribe`; a human can author a value with "
                           "--edits)", **ctx)
            continue
        if fid not in CANONICAL_FIXES:
            _skip(skipped, f"{fid} is not mapped to a WordPress field by this connector "
                           "(schema and markup are rendered by the theme/plugin)", **ctx)
            continue
        verdict = compute_applicability(fid, locator_confidence="exact", routes_served=1)
        if verdict != "safe":
            _skip(skipped, f"applicability is {verdict}; only safe fixes are planned", **ctx)
            continue
        target = target_by_url(f.get("url"), ctx)
        if target is None:
            continue
        ptype, item = target
        link = item["link"]

        def check(before: str, fid=fid, link=link) -> tuple[str | None, str]:
            if fid == "seo.canonical.missing":
                if before.strip():
                    return (("the canonical field is not empty; the finding does not "
                             "match the site's current state"), link)
                return None, link
            if (not before or before.startswith(("http:", "https:", "//"))
                    or norm_link(urljoin(link, before)) != norm_link(link)):
                return (("the stored canonical is not a self-reference to this item's "
                         "link; not rewritten"), link)
            return None, link
        propose(ptype, item, "canonical", link, fid, ctx, check)

    for row in edit_rows:
        if not isinstance(row, dict):
            _skip(skipped, "an edits entry is not an object", source="human-edit")
            continue
        field = row.get("field")
        ctx = {"source": "human-edit", "field": field if isinstance(field, str) else None}
        if field in ("robots", "noindex", "nofollow"):
            _skip(skipped, "robots/noindex is a protected surface; OmniRank never writes it",
                  **ctx)
            continue
        if field not in FIELDS:
            _skip(skipped, f"unknown field; only {', '.join(FIELDS)} can be edited", **ctx)
            continue
        if "url" in row:
            ctx["url"] = row["url"] if isinstance(row["url"], str) else None
            target = target_by_url(row["url"], ctx)
        else:
            ptype, pid = row.get("type"), row.get("id")
            item = by_id.get((ptype, pid)) if ptype in POST_TYPES and _is_id(pid) else None
            target = (ptype, item) if item else None
            if target is None:
                _skip(skipped, "no published post or page in the listing has this type/id",
                      **ctx)
        if target is None:
            continue
        value = row.get("value")
        why = validate_value(field, value, site)
        if why:
            _skip(skipped, why, **ctx)
            continue
        propose(target[0], target[1], field, value, "human-edit", ctx)

    return {"kind": PLAN_KIND, "version": PLAN_VERSION, "site": site.base,
            "createdOn": clock.today().isoformat(), "plugin": plugin.name if plugin else None,
            "pluginsDetected": plugins, "changes": changes, "skipped": skipped,
            "note": STAGING_NOTE}


def format_change(change: dict) -> list[str]:
    return [f"  {change['type']}/{change['id']}  {safe(change['link'])}",
            (f"    {change['field']} ({change['transport']} key {safe(change['key'])}), "
             f"from {safe(change['source'])}"),
            f"    - {safe(json.dumps(change['before'], ensure_ascii=False))}",
            f"    + {safe(json.dumps(change['after'], ensure_ascii=False))}"]


def format_plan(plan: dict) -> str:
    lines = [(f"WordPress plan for {safe(plan['site'])} (SEO plugin: "
              f"{plan['plugin'] or 'none usable'}): {len(plan['changes'])} change(s), "
              f"{len(plan['skipped'])} skipped")]
    if plan.get("plugin") in PLUGINS:
        lines.append(f"  key names: {PLUGINS[plan['plugin']].verification['write']}")
    for change in plan["changes"]:
        lines.extend(format_change(change))
    for s in plan["skipped"]:
        where = s.get("url") or ""
        lines.append(f"  skipped {safe(s.get('source') or '')} {safe(where)}: "
                     f"{safe(s['reason'])}")
    lines.append(f"  {STAGING_NOTE}")
    return "\n".join(lines)
