"""``omnirank pack local``: local SEO checks from files you already have (spec B13).

Read-only and offline. Under ``--root`` (HTML/markdown pages and ``omnirank.config.json``)
it:

* gathers every place the name, phone and address are stated (config ``nap``, LocalBusiness
  JSON-LD, ``tel:`` links, ``<address>`` elements, footers) and compares them after
  normalisation (Bengali/Arabic-Indic digits, phone punctuation and country-code prefixes,
  street abbreviations, legal suffixes);
* compares opening hours between the config and the markup, and the markup with the page;
* builds a LocalBusiness JSON-LD *proposal* through the schema generator's no-fabrication
  gate: every value comes from the config or from existing page markup, anything else is
  listed as a gap. It never emits ``Review`` or ``AggregateRating``;
* checks existing review markup against Google's published rules for it (self-serving
  reviews on a business's own markup, ratings the page does not show);
* lists the Google Business Profile steps that only a person can do as a MANUAL checklist.

Nothing is fetched and nothing is written. NAP consistency is ``[correlational]``; the
markup and review rules are ``[guideline]``.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

from ..schema.catalog import SPECS, _has_token, _to_rec, catalog_types, generate_catalog, merge_rec
from ..schema.catalog import norm as schema_norm
from ..schema.core import dump_jsonld, render_script_tag
from ..schema.extract import facts_from_html
from ..schema.gate import Fact
from ..schema.validate import validate
from ..schema.vocab import is_subtype, rating_problem
from .entity import collect_names, names_match
from .model import ADVICE, ERROR, WARNING, PackError, PackFinding
from .sitescan import Page, Site, is_local_type, is_org_type, node_types, scan_site
from .textsafe import clean

CORR, GUIDE, STD = "[correlational]", "[guideline]", "[standard]"
REVIEW_RULES_URL = "https://developers.google.com/search/docs/appearance/structured-data/review-snippet"
GBP_GUIDELINES_URL = "https://support.google.com/business/answer/3038177"
_UNVERIFIED = "UNVERIFIED (source not fetched; this tool makes no live lookups)"
DAYS = ("Mo", "Tu", "We", "Th", "Fr", "Sa", "Su")
FULL_DAYS = {"monday": "Mo", "tuesday": "Tu", "wednesday": "We", "thursday": "Th",
             "friday": "Fr", "saturday": "Sa", "sunday": "Su"}
DAY_NAMES = {v: k.capitalize() for k, v in FULL_DAYS.items()}
ABBREVIATIONS = {"st": "street", "rd": "road", "ave": "avenue", "av": "avenue",
                 "blvd": "boulevard", "dr": "drive", "ln": "lane", "ste": "suite",
                 "fl": "floor", "apt": "apartment", "hwy": "highway", "sq": "square"}
MIN_PHONE_SUFFIX = 8          # digits of the national number that must match ...
MAX_COUNTRY_PREFIX = 4        # ... after a country code (+ trunk 0) of at most this length
ADDRESS_SEQUENCE_RATIO = 0.85  # free-text vs free-text address similarity (ordered tokens)

_DIGITS = "0-9٠-٩۰-۹०-९০-৯"
_PHONE = re.compile(rf"(?<![\w+])(?:\+|00)?\(?[{_DIGITS}](?:[{_DIGITS}\s().\-–]{{5,24}}"
                    rf"[{_DIGITS}])")
_DATE_LIKE = re.compile(r"\d{4}[-./]\d{1,2}[-./]\d{1,2}|\d{1,2}[-./]\d{1,2}[-./]\d{2,4}")
_EXT = re.compile(r"\s*(?:ext\.?|extension|x)\s*\d+\s*$", re.IGNORECASE)
_HOURS = re.compile(r"(?P<days>[A-Za-z]{2}(?:\s*[-,]\s*[A-Za-z]{2})*)\s+"
                    r"(?P<o>\d{1,2}:\d{2})\s*-\s*(?P<c>\d{1,2}:\d{2})")


def ascii_digits(text: str) -> str:
    out = []
    for ch in text:
        if ch.isdigit() and not ch.isascii():
            try:
                out.append(str(unicodedata.decimal(ch)))
                continue
            except ValueError:
                pass
        out.append(ch)
    return "".join(out)


# --- phones -------------------------------------------------------------------------------------


def _phone_parts(raw: str) -> tuple[bool, str]:
    """(is_international, digits) of a phone string."""
    text = _EXT.sub("", ascii_digits(raw.strip()))
    text = re.sub(r"\(\s*0\s*\)", "", text)
    intl = text.lstrip().startswith("+") or re.sub(r"[^\d+]", "", text).startswith("00")
    digits = re.sub(r"\D", "", text)
    if digits.startswith("00") and not text.lstrip().startswith("+"):
        digits = digits[2:]
    return intl, digits


def phones_match(a: str, b: str) -> bool:
    ia, da = _phone_parts(a)
    ib, db = _phone_parts(b)
    if not da or not db:
        return False
    if ia == ib:
        return da == db if ia else da.lstrip("0") == db.lstrip("0")
    intl, nat = (da, db.lstrip("0")) if ia else (db, da.lstrip("0"))
    return (len(nat) >= MIN_PHONE_SUFFIX and intl.endswith(nat)
            and 1 <= len(intl) - len(nat) <= MAX_COUNTRY_PREFIX)


def _plausible_phone(text: str) -> bool:
    if _DATE_LIKE.fullmatch(text.strip()):
        return False
    digits = re.sub(r"\D", "", ascii_digits(text))
    if not 8 <= len(digits) <= 15:
        return False
    lead = text.strip().lstrip("(")
    if lead.startswith("+") or ascii_digits(lead).startswith("00"):
        return True
    # unprefixed numbers need visible structure (a separator), so an unbroken run of digits
    # (a registration or VAT number) is not taken for a phone
    structured = bool(re.search(r"\d[\s().\-\u2013]+\d", ascii_digits(text)))
    return structured and (ascii_digits(lead).startswith("0") or len(digits) >= 10)


def find_phones(text: str) -> list[str]:
    out = []
    for m in list(_PHONE.finditer(text))[:20]:
        cand = m.group(0).strip()
        if _plausible_phone(cand):
            out.append(clean(cand, 40))
    return out


# --- addresses -----------------------------------------------------------------------------------


def norm_address_tokens(text: str) -> list[str]:
    s = unicodedata.normalize("NFKC", ascii_digits(text)).casefold()
    toks, cur = [], []
    for ch in s:
        if unicodedata.category(ch)[0] in "LMN":
            cur.append(ch)
        elif cur:
            toks.append("".join(cur))
            cur = []
    if cur:
        toks.append("".join(cur))
    return [ABBREVIATIONS.get(t, t) for t in toks]


def _addr_parts(addr) -> dict | None:
    if isinstance(addr, str):
        t = clean(addr, 500)
        return {"text": t} if t else None
    if isinstance(addr, dict):
        parts = {k: clean(addr.get(k), 200) for k in
                 ("streetAddress", "addressLocality", "addressRegion", "postalCode",
                  "addressCountry") if isinstance(addr.get(k), (str, int))}
        if not parts:
            return None
        parts["text"] = ", ".join(v for v in parts.values() if v)
        return parts
    return None


def _find_run(hay: list[str], needle: list[str]) -> int:
    n = len(needle)
    for i in range(len(hay) - n + 1):
        if hay[i:i + n] == needle:
            return i
    return -1


def address_status(ref: dict, text: str) -> str:
    """``match`` | ``incomplete`` | ``mismatch`` of ``text`` against a reference address.

    Against a structured reference (street and/or postal code) the street must appear as a
    contiguous run of normalised tokens, in order ("12 Road 5" is not "House 5, Road 12"),
    and the postal code must appear too. A text with the street but no postal-code-like
    token at all is ``incomplete`` (not a conflict); a different postal-like token is a
    ``mismatch``. Free text against free text compares ordered token sequences
    (``ADDRESS_SEQUENCE_RATIO``). Heuristic: a legitimate reordering ("Road 5, House 12")
    reads as a mismatch, and a text that repeats the street with another city can match."""
    toks = norm_address_tokens(text)
    street = norm_address_tokens(ref.get("streetAddress", ""))
    postal = norm_address_tokens(ref.get("postalCode", ""))
    if not street and not postal:
        import difflib
        ratio = difflib.SequenceMatcher(None, norm_address_tokens(ref.get("text", "")),
                                        toks).ratio()
        return "match" if ratio >= ADDRESS_SEQUENCE_RATIO else "mismatch"
    rest = toks
    if street:
        i = _find_run(toks, street)
        if i < 0:
            return "mismatch"
        rest = toks[:i] + toks[i + len(street):]
    if not postal or _find_run(toks, postal) >= 0:
        return "match"
    return "mismatch" if any(t.isdigit() and 4 <= len(t) <= 6 for t in rest) else "incomplete"


# --- hours ---------------------------------------------------------------------------------------


def _valid_time(t: str) -> bool:
    h, _, m = t.partition(":")
    if not (h.isdigit() and m.isdigit() and len(m) == 2):
        return False
    hh, mm = int(h), int(m)
    return (hh < 24 and mm < 60) or (hh == 24 and mm == 0)


def parse_hours(text: str) -> list[tuple[str, str, str]] | None:
    """``"Mo-Fr 09:00-17:00"`` -> [(day, opens, closes), ...]; None when it cannot be read.
    Two-letter English day codes only (Mo Tu We Th Fr Sa Su; Bengali or full names are
    reported as unparsed). Ranges may wrap (Sa-Th). Times are HH:MM, 24:00 allowed as a
    close; an equal open and close time is refused as ambiguous."""
    m = _HOURS.fullmatch(text.strip())
    if not m:
        return None
    o, c = m["o"], m["c"]
    if not (_valid_time(o) and _valid_time(c)):
        return None
    if o.zfill(5) == c.zfill(5):
        return None            # 09:00-09:00, 00:00-00:00, 24:00-24:00 are ambiguous: refused
    days: list[str] = []
    for chunk in re.split(r"\s*,\s*", m["days"]):
        ends = [d.capitalize() for d in re.split(r"\s*-\s*", chunk)]
        if any(d not in DAYS for d in ends):
            return None
        if len(ends) == 1:
            days.append(ends[0])
        else:
            i, j = DAYS.index(ends[0]), DAYS.index(ends[1])
            days += DAYS[i:j + 1] if i <= j else DAYS[i:] + DAYS[:j + 1]    # Sa-Th wraps
    pad = lambda t: t if len(t) == 5 else "0" + t
    return [(d, pad(o), pad(c)) for d in days]


def _fmt(entry: tuple[str, str, str]) -> str:
    return f"{entry[0]} {entry[1]}-{entry[2]}"


def _time_variants(t: str) -> set[str]:
    h, m = int(t[:2]), t[3:5]
    out = {f"{h:02d}:{m}", f"{h}:{m}"}
    ap = "am" if h % 12 == h and h < 12 else "pm"
    h12 = h % 12 or 12
    out |= {f"{h12}:{m} {ap}", f"{h12}:{m}{ap}"}
    if m == "00":
        out |= {f"{h12} {ap}", f"{h12}{ap}"}
    return out


def _text_has_time(text: str, t: str) -> bool:
    return any(re.search(rf"(?<![\d:]){re.escape(v)}(?![\d])", text) for v in _time_variants(t))


def _page_text_for_times(text: str) -> str:
    s = ascii_digits(text).casefold().replace(" ", " ").replace("\xa0", " ")
    return s.replace("a.m.", "am").replace("p.m.", "pm")


# --- report ---------------------------------------------------------------------------------------


@dataclass
class LocalReport:
    root: str
    findings: list[PackFinding] = field(default_factory=list)
    nap: dict = field(default_factory=dict)
    hours: dict = field(default_factory=dict)
    schema: dict = field(default_factory=lambda: {"existing": [], "proposal": None,
                                                  "entities": []})
    reviews: dict = field(default_factory=dict)
    checklist: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"root": self.root, "writes": False, "network": False,
                "findings": [f.to_dict() for f in self.findings], "nap": self.nap,
                "hours": self.hours, "schema": self.schema, "reviews": self.reviews,
                "checklist": self.checklist, "notes": self.notes}

    def to_text(self) -> str:
        out = [f"omnirank pack local: {clean(self.root)}",
               "  reads files, writes nothing; no live lookups"]
        for key in ("name", "phone", "address"):
            n = self.nap.get(key)
            if not n:
                out.append(f"  {key}: not found in config, markup, footer or address elements")
                continue
            out.append(f"  {key}: reference {clean(n['reference'])!r} "
                       f"({len(n['consistent'])} matching source(s), "
                       f"{len(n['variants'])} different variant(s))")
            out += [f"      differs: {clean(v['value'])!r} in {clean(', '.join(v['sources']))}"
                    for v in n["variants"]]
        h = self.hours
        out.append(f"  opening hours: config {len(h.get('config', []))} entr(ies); markup on "
                   f"{len(h.get('markup', {}))} page(s)")
        n = sum(1 for f in self.findings if f.severity in ("error", "warning"))
        out.append(f"  findings: {n} error(s)/warning(s), "
                   f"{sum(1 for f in self.findings if f.severity == ADVICE)} advice")
        for f in self.findings:
            where = f"  {f.location}" if f.location else ""
            out += [f"  [{f.severity}] {f.evidence} {f.id}{where}", f"      {clean(f.message, 600)}"]
        existing = self.schema["existing"]
        out.append("  existing LocalBusiness markup: "
                   + (", ".join(f"{e['page']} ({'/'.join(e['types'])})" for e in existing)
                      if existing else "none"))
        p = self.schema["proposal"]
        if p is None:
            out.append("  LocalBusiness proposal: not generated (no structured NAP data in the "
                       "config or in existing markup; nothing is invented)")
        else:
            out.append(f"  {p['type']} proposal, built only from the sources listed below "
                       "(paste it yourself; nothing was written):")
            out += [f"  WARNING: {clean(w, 400)}" for w in p.get("warnings", [])]
            out.append(render_script_tag(p["jsonld"]))
            out += [f"      {k} <- {clean(v)}" for k, v in p["sources"].items()]
            out += [f"      omitted {g['property']}: {clean(g['reason'], 200)}"
                    for g in p["omitted"] if g["required"] or "no value" not in g["reason"]][:12]
            out += [f"      note: {clean(x, 300)}" for x in p["notes"]]
        out.append("  Review and AggregateRating markup is never generated by this pack: a "
                   "business's own reviews are self-serving, and review data must be real and "
                   f"visible on the page ({REVIEW_RULES_URL}, checked_on: {_UNVERIFIED}).")
        out.append("  Google Business Profile checklist (MANUAL steps; nothing was looked up):")
        for c in self.checklist:
            out.append(f"    - {c['label']} {c['evidence']}")
            out.append(f"        {clean(c['step'], 500)}")
        out += [f"  note: {clean(x, 400)}" for x in self.notes]
        return "\n".join(out)


class _Run:
    def __init__(self, site: Site):
        self.site = site
        self.rep = LocalReport(str(site.root), notes=list(site.notes))

    def add(self, id_, severity, message, evidence, path=None):
        self.rep.findings.append(PackFinding(id_, severity, message, evidence, path))


def _lb_nodes(page: Page) -> list[dict]:
    return [n for n in page.jsonld if any(is_local_type(t) for t in node_types(n))]


def _str(v) -> str | None:
    return clean(v, 300) if isinstance(v, str) and v.strip() else None


# --- NAP -----------------------------------------------------------------------------------------


def _cluster(values: list[tuple[str, str, str]], same) -> list[dict]:
    clusters: list[dict] = []
    for src, value, _page in values:
        for c in clusters:
            if same(value, c["value"]):
                c["sources"].append(src)
                break
        else:
            clusters.append({"value": value, "sources": [src]})
    return clusters


def _nap_phone(run: _Run) -> list[tuple[str, str, str]]:
    site, found = run.site, []
    cfg = _str(((site.config or {}).get("nap") or {}).get("phone"))
    if cfg:
        found.append(("config:nap.phone", cfg, ""))
    for page in site.pages:
        for node in _lb_nodes(page):
            raw = node.get("telephone")
            for v in (raw if isinstance(raw, list) else [raw]):
                if (s := _str(v)):
                    found.append((f"{page.rel} (schema)", s, page.rel))
        for v in page.tel:
            if (s := _str(v)):
                found.append((f"{page.rel} (tel link)", s, page.rel))
        for v in page.itemprops.get("telephone", []):
            found.append((f"{page.rel} (itemprop)", clean(v, 60), page.rel))
        for label, text in (("footer", page.footer), ("address element", " ".join(page.addresses))):
            for ph in find_phones(text):
                found.append((f"{page.rel} ({label})", ph, page.rel))
    seen, out = set(), []
    for item in found:
        if (item[0], item[1]) not in seen:
            seen.add((item[0], item[1]))
            out.append(item)
    return out


def _nap_check(run: _Run) -> None:
    site, nap = run.site, run.rep.nap
    phones = _nap_phone(run)
    pc = _cluster(phones, phones_match)
    if pc:
        nap["phone"] = {"reference": pc[0]["value"], "variants": pc[1:],
                        "consistent": pc[0]["sources"]}
        for v in pc[1:]:
            page = v["sources"][0].split(" (")[0] if "config:" not in v["sources"][0] else None
            run.add("local.nap.phone-inconsistent", WARNING,
                    f"phone {v['value']!r} ({', '.join(v['sources'][:3])}) differs from "
                    f"{pc[0]['value']!r} used in {len(pc[0]['sources'])} other place(s); "
                    "use one number everywhere", CORR, page)
    names = collect_names(site)
    nc = _cluster([(s, v, "") for s, v in names], names_match)
    if nc:
        nap["name"] = {"reference": nc[0]["value"], "variants": nc[1:],
                       "consistent": nc[0]["sources"]}
        for v in nc[1:]:
            run.add("local.nap.name-inconsistent", WARNING,
                    f"the business name is written {v['value']!r} in "
                    f"{', '.join(v['sources'][:3])} but {nc[0]['value']!r} elsewhere "
                    f"({len(nc[0]['sources'])} place(s)); use one form", CORR,
                    v["sources"][0].split(" (")[0])
    _address_check(run)
    if not any(nap.get(k) for k in ("phone", "name", "address")):
        run.add("local.nap.none", ADVICE,
                "no name, phone or address found in the config, LocalBusiness markup, tel: links, "
                "footers or <address> elements; nothing to compare and nothing to generate", CORR)


def _address_occurrences(run: _Run) -> list[tuple[str, dict, str]]:
    site = run.site
    occ: list[tuple[str, dict, str]] = []
    cnap = (site.config or {}).get("nap") or {}
    cparts = {k: clean(cnap[a], 200) for k, a in (
        ("streetAddress", "street"), ("addressLocality", "city"), ("addressRegion", "region"),
        ("postalCode", "postalCode"), ("addressCountry", "country")) if cnap.get(a)}
    if cparts:
        cparts["text"] = ", ".join(cparts.values())
        occ.append(("config:nap", cparts, ""))
    for page in site.pages:
        for node in _lb_nodes(page):
            if (p := _addr_parts(node.get("address"))):
                occ.append((f"{page.rel} (schema)", p, page.rel))
        for text in page.addresses:
            occ.append((f"{page.rel} (address element)", {"text": text}, page.rel))
    return occ


def _address_check(run: _Run) -> None:
    occ = _address_occurrences(run)
    if not occ:
        return
    ref_src, ref, _ = next(((s, p, g) for s, p, g in occ if "streetAddress" in p or
                            "postalCode" in p), occ[0])
    consistent, variants, incomplete = [ref_src], [], []
    for src, parts, page in occ:
        if src == ref_src:
            continue
        status = address_status(ref, parts["text"])
        if status == "match":
            consistent.append(src)
        elif status == "incomplete":
            incomplete.append(src)
            run.add("local.nap.address-incomplete", ADVICE,
                    f"address {parts['text']!r} in {src} matches the reference street "
                    f"({ref['text']!r} from {ref_src}) but has no postal code; adding it makes "
                    "the NAP unambiguous", CORR, page or None)
        else:
            variants.append({"value": parts["text"], "sources": [src]})
            run.add("local.nap.address-inconsistent", WARNING,
                    f"address {parts['text']!r} in {src} does not match the reference "
                    f"{ref['text']!r} from {ref_src} (ordered street tokens and postal code; "
                    "a heuristic)", CORR, page or None)
    run.rep.nap["address"] = {"reference": ref["text"], "variants": variants,
                              "consistent": consistent, "incomplete": incomplete}


# --- hours ---------------------------------------------------------------------------------------


def _spec_entries(node: dict, run: _Run, rel: str) -> list[tuple[str, str, str]]:
    out: list[tuple[str, str, str]] = []
    specs = node.get("openingHoursSpecification")
    for spec in (specs if isinstance(specs, list) else [specs] if specs else []):
        if not isinstance(spec, dict):
            continue
        days = spec.get("dayOfWeek")
        opens, closes = spec.get("opens"), spec.get("closes")
        if not (isinstance(opens, str) and isinstance(closes, str)):
            continue
        o, c = opens[:5], closes[:5]
        if not (_valid_time(o) and _valid_time(c)):
            continue
        for d in (days if isinstance(days, list) else [days]):
            key = FULL_DAYS.get(str(d).rsplit("/", 1)[-1].casefold())
            if key:
                out.append((key, o, c))
    raw = node.get("openingHours")
    for text in (raw if isinstance(raw, list) else [raw] if raw else []):
        if not isinstance(text, str):
            continue
        parsed = parse_hours(text)
        if parsed is None:
            run.add("local.hours.unparsed", ADVICE,
                    f"openingHours {clean(text, 80)!r} is not in the 'Mo-Fr 09:00-17:00' form "
                    "this pack can compare", GUIDE, rel)
        else:
            out += parsed
    return out


def _hours_check(run: _Run) -> None:
    site, hours = run.site, run.rep.hours
    order = lambda e: (DAYS.index(e[0]), e[1], e[2])
    cfg: list[tuple[str, str, str]] = []
    for text in ((site.config or {}).get("nap") or {}).get("openingHours") or []:
        parsed = parse_hours(text) if isinstance(text, str) else None
        if parsed is None:
            run.add("local.hours.unparsed", ADVICE,
                    f"config nap.openingHours entry {clean(text, 80)!r} is not in the "
                    "'Mo-Fr 09:00-17:00' form this pack can compare", GUIDE)
        else:
            cfg += parsed
    markup: dict[str, list[tuple[str, str, str]]] = {}
    lb_seen = False
    for page in site.pages:
        for node in _lb_nodes(page):
            lb_seen = True
            ent = _spec_entries(node, run, page.rel)
            if ent:
                markup.setdefault(page.rel, []).extend(ent)
    hours["config"] = [_fmt(e) for e in sorted(set(cfg), key=order)]
    hours["markup"] = {rel: [_fmt(e) for e in sorted(set(v), key=order)]
                       for rel, v in markup.items()}
    if not cfg and not markup:
        if lb_seen or (site.config or {}).get("nap"):
            run.add("local.hours.none", ADVICE,
                    "no opening hours in the config or in any LocalBusiness markup", GUIDE)
        return
    ref_label, ref = ("config nap.openingHours", set(cfg)) if cfg else (
        next(iter(markup)), set(next(iter(markup.values()))))
    for rel, ent in markup.items():
        s = set(ent)
        if rel != ref_label and s != ref:
            missing = sorted(ref - s, key=order)
            extra = sorted(s - ref, key=order)
            parts = ([f"lacks {', '.join(_fmt(e) for e in missing)}"] if missing else []) + \
                    ([f"adds {', '.join(_fmt(e) for e in extra)}"] if extra else [])
            run.add("local.hours.mismatch", WARNING,
                    f"opening-hours markup in {rel} differs from {ref_label}: "
                    + "; ".join(parts), GUIDE, rel)
        page = next(p for p in site.pages if p.rel == rel)
        text = _page_text_for_times(page.text)
        times = sorted({t for e in s for t in (e[1], e[2])})
        absent = [t for t in times if not _text_has_time(text, t)]
        if absent:
            run.add("local.hours.not-visible", ADVICE,
                    f"the opening-hours markup in {rel} uses times the page text does not "
                    f"show ({', '.join(absent)}); markup should match what visitors can see",
                    GUIDE, rel)


# --- reviews -------------------------------------------------------------------------------------


def _count_text(v) -> str:
    return str(int(v)) if isinstance(v, float) and v.is_integer() else str(v)


def _review_check(run: _Run) -> None:
    flagged = []
    for page in run.site.pages:
        text = schema_norm(ascii_digits(page.text))
        items: list[tuple] = []
        for node in _lb_nodes(page) + [n for n in page.jsonld if n not in _lb_nodes(page)
                                       and any(is_org_type(t) for t in node_types(n))]:
            items.append((node.get("aggregateRating"), node.get("review"), "own markup"))
        for node in page.jsonld:
            reviewed = node.get("itemReviewed")
            if "Review" in node_types(node) and isinstance(reviewed, dict) and any(
                    is_local_type(t) or is_org_type(t) for t in node_types(reviewed)):
                items.append((None, [node], "a standalone Review of the business"))
        for agg, rev, kind in items:
            if not agg and not rev:
                continue
            flagged.append(page.rel)
            run.add("local.review.self-serving", WARNING,
                    f"this business's {kind} carries "
                    + " and ".join(x for x, v in (("aggregateRating", agg), ("review", rev)) if v)
                    + ". Reviews a business writes about itself are self-serving and not "
                      "eligible for review rich results under Google's review-snippet rules "
                      f"({REVIEW_RULES_URL}; checked_on: {_UNVERIFIED}). Remove it unless it "
                      "marks up a real third-party review shown on the page", GUIDE, page.rel)
            if isinstance(agg, dict):
                why = rating_problem(agg)
                if why:
                    run.add("local.review.rating-range", ERROR,
                            f"aggregateRating is out of range: {why}", GUIDE, page.rel)
                shown = []
                for key in ("ratingValue", "reviewCount", "ratingCount"):
                    if key in agg and agg[key] not in (None, ""):
                        val = schema_norm(ascii_digits(_count_text(agg[key])))
                        if not _has_token(text, val):
                            shown.append(f"{key} {_count_text(agg[key])}")
                if shown:
                    run.add("local.review.not-visible", ERROR,
                            "aggregateRating marks up values the page text does not show: "
                            + ", ".join(shown) + ". Markup for content visitors cannot see "
                            "breaks Google's structured-data guidelines", GUIDE, page.rel)
            for r in (rev if isinstance(rev, list) else [rev] if isinstance(rev, dict) else []):
                if not isinstance(r, dict):
                    continue
                rr = r.get("reviewRating")
                if isinstance(rr, dict) and (why := rating_problem(rr)):
                    run.add("local.review.rating-range", ERROR,
                            f"a marked-up review's rating is out of range: {why}", GUIDE,
                            page.rel)
                author = r.get("author")
                name = schema_norm(author.get("name", "") if isinstance(author, dict)
                                   else author or "")
                if not name or not _has_token(text, name):
                    run.add("local.review.not-visible", ERROR,
                            f"a marked-up review by {clean(name or '(no author)', 80)!r} is not "
                            "shown on the page", GUIDE, page.rel)
    run.rep.reviews = {"pagesWithOwnReviewMarkup": sorted(set(flagged)), "generated": False}


# --- schema proposal -------------------------------------------------------------------------------

_KEEP = ("name", "telephone", "email", "url", "image", "description", "priceRange", "address",
         "geo")


def _config_record(site: Site) -> dict:
    cfg = site.config or {}
    nap = {k: (clean(v, 300) if isinstance(v, str) else v)
           for k, v in (cfg.get("nap") or {}).items()}
    name = clean((cfg.get("site") or {}).get("name") or "", 300) or None
    rec: dict = {}
    if name:
        rec["name"] = Fact(name, "config:site.name")
    if cfg.get("site", {}).get("url"):
        rec["url"] = Fact(cfg["site"]["url"].rstrip("/") + "/", "config:site.url")
    for key, src in (("telephone", "phone"), ("email", "email")):
        if nap.get(src):
            rec[key] = Fact(nap[src], f"config:nap.{src}")
    addr = {k: Fact(nap[a], f"config:nap.{a}") for k, a in (
        ("streetAddress", "street"), ("addressLocality", "city"), ("addressRegion", "region"),
        ("postalCode", "postalCode"), ("addressCountry", "country")) if nap.get(a)}
    if addr:
        rec["address"] = addr
    geo = nap.get("geo")
    if isinstance(geo, dict) and "lat" in geo and "lng" in geo:
        rec["geo"] = {"latitude": Fact(geo["lat"], "config:nap.geo.lat"),
                      "longitude": Fact(geo["lng"], "config:nap.geo.lng")}
    specs = []
    for n, text in enumerate(nap.get("openingHours") or []):
        parsed = parse_hours(text) if isinstance(text, str) else None
        if not parsed:
            continue
        days = [d for d, _o, _c in parsed]
        where = f"config:nap.openingHours[{n}]"
        specs.append({"dayOfWeek": Fact([DAY_NAMES[d] for d in days] if len(days) > 1
                                        else DAY_NAMES[days[0]], where),
                      "opens": Fact(parsed[0][1], where), "closes": Fact(parsed[0][2], where)})
    if specs:
        rec["openingHoursSpecification"] = specs
    return rec


def _jsonld_record(run: _Run) -> tuple[dict, str | None]:
    nodes = [(p.rel, n) for p in run.site.pages for n in _lb_nodes(p)]
    if not nodes:
        return {}, None
    rel, node = next(((r, n) for r, n in nodes if n.get("telephone") or n.get("address")),
                     nodes[0])
    keep = {k: node[k] for k in _KEEP if k in node}
    specs = node.get("openingHoursSpecification")
    if isinstance(specs, (list, dict)):
        keep["openingHoursSpecification"] = specs
    clean_keep = _strip_meta(keep)
    return (_to_rec(clean_keep, f"input:jsonld:{rel}") or {}), rel


def _strip_meta(obj):
    if isinstance(obj, dict):
        return {k: _strip_meta(v) for k, v in obj.items() if not str(k).startswith("@")}
    if isinstance(obj, list):
        return [_strip_meta(v) for v in obj]
    if isinstance(obj, str):
        return clean(obj, 2000)
    return obj


def _entities(run: _Run) -> list[dict]:
    """Distinct business entities (NAP) stated in the config and in LocalBusiness markup.

    Two statements are the same entity unless they conflict: both have a phone and the
    phones differ, or both have an address and it is a mismatch. Names are ignored."""
    cands: list[dict] = []
    cfg = (run.site.config or {}).get("nap") or {}
    cparts = {k: clean(cfg[a], 200) for k, a in (
        ("streetAddress", "street"), ("addressLocality", "city"), ("addressRegion", "region"),
        ("postalCode", "postalCode"), ("addressCountry", "country")) if cfg.get(a)}
    if cparts:
        cparts["text"] = ", ".join(cparts.values())
    cphone = _str(cfg.get("phone"))
    if cphone or cparts:
        cands.append({"source": "config:nap", "phone": cphone, "address": cparts or None})
    for page in run.site.pages:
        for node in _lb_nodes(page):
            raw = node.get("telephone")
            phone = _str(raw[0] if isinstance(raw, list) and raw else raw)
            addr = _addr_parts(node.get("address"))
            if phone or addr:
                cands.append({"source": f"{page.rel} (schema)", "phone": phone, "address": addr})
    groups: list[dict] = []
    for c in cands:
        for g in groups:
            ref = g["address"] or {}
            clash = (c["phone"] and g["phone"] and not phones_match(c["phone"], g["phone"])) or \
                (c["address"] and g["address"]
                 and address_status(ref, c["address"]["text"]) == "mismatch")
            if not clash:
                g["sources"].append(c["source"])
                g["phone"] = g["phone"] or c["phone"]
                g["address"] = g["address"] or c["address"]
                break
        else:
            groups.append({"sources": [c["source"]], "phone": c["phone"],
                           "address": c["address"]})
    return [{"sources": g["sources"], "phone": g["phone"],
             "address": g["address"]["text"] if g["address"] else None} for g in groups]


def _proposal(run: _Run) -> None:
    site = run.site
    entities = _entities(run)
    run.rep.schema["entities"] = entities
    if len(entities) > 1:
        listing = "; ".join(f"[{', '.join(e['sources'][:3])}] phone {e['phone'] or '-'}, "
                            f"address {e['address'] or '-'}" for e in entities)
        run.add("local.multi-location", WARNING,
                f"multi-location detected: {len(entities)} entities with different phone or "
                f"address: {listing}. A LocalBusiness proposal describes one entity, so none "
                "was generated and config values were not mixed with markup from another "
                "location. Run the pack once per location (one site root or config each)",
                GUIDE)
        return
    rec_cfg = _config_record(site)
    rec_ld, ld_rel = _jsonld_record(run)
    rec = merge_rec(rec_cfg, rec_ld)
    home = site.home()
    facts: dict = {}
    if home and home.html:
        facts = dict(facts_from_html(home.html, (site.config or {}).get("site", {}).get("url")))
    if "page.url" not in facts and "url" in rec:
        facts["page.url"] = rec["url"]
    if "telephone" not in rec:
        tels = [(p.rel, t) for p in site.pages for t in p.tel if _str(t)]
        if tels and all(phones_match(tels[0][1], t) for _r, t in tels):
            rec["telephone"] = Fact(_str(tels[0][1]), f"html:a[href^=tel:] in {tels[0][0]}")
    if "name" not in rec and "site.name" in facts:
        rec["name"] = facts["site.name"]
    cfg_type = ((site.config or {}).get("site") or {}).get("entityType")
    type_ = cfg_type if (cfg_type in catalog_types() and cfg_type in SPECS
                         and is_subtype(cfg_type, "LocalBusiness")) else "LocalBusiness"
    if "name" not in rec or not ("telephone" in rec or "address" in rec):
        return
    result = generate_catalog(type_, facts, records=(rec,))
    graph = result.jsonld.get("@graph") or []
    if not graph:
        return
    notes = list(result.notes)
    if type_ != cfg_type:
        notes.append(f"site.entityType {cfg_type!r} is not a LocalBusiness type, so "
                     "LocalBusiness is used" if cfg_type else
                     "no site.entityType in the config; LocalBusiness is used")
    notes.append("Never included: aggregateRating and review. Own-business reviews are "
                 "self-serving, and review markup needs real reviews visible on the page.")
    if ld_rel:
        notes.append(f"values missing from the config were read from the LocalBusiness markup "
                     f"in {ld_rel} (config values win)")
    report = validate(result.jsonld)
    warnings = [f"visible/markup NAP conflict ({f.id}): {clean(f.message, 300)}"
                for f in run.rep.findings
                if f.id in ("local.nap.phone-inconsistent", "local.nap.address-inconsistent")]
    run.rep.schema["proposal"] = {
        "warnings": warnings,
        "type": type_, "jsonld": result.jsonld, "script": render_script_tag(result.jsonld),
        "omitted": [g.to_dict() for g in result.omitted], "sources": result.sources,
        "notes": notes, "validation": report.to_dict(), "evidence": result.evidence}
    dump_jsonld(result.jsonld)


def _existing_schema(run: _Run) -> None:
    for page in run.site.pages:
        nodes = _lb_nodes(page)
        if not nodes:
            continue
        types = sorted({t for n in nodes for t in node_types(n)})
        run.rep.schema["existing"].append({"page": page.rel, "types": types})
        report = validate({"@context": "https://schema.org", "@graph": nodes})
        if report.invalid:
            shown = "; ".join(f"{i.path}: {i.message}" for i in report.invalid[:3])
            more = len(report.invalid) - 3
            run.add("local.schema.invalid", WARNING,
                    f"{len(report.invalid)} problem(s) in the LocalBusiness markup: {shown}"
                    + (f"; and {more} more" if more > 0 else ""), STD, page.rel)
        req = [i for i in report.not_eligible if i.level == "required"]
        if req:
            run.add("local.schema.required-missing", ADVICE,
                    "Google's LocalBusiness documentation asks for "
                    + ", ".join(sorted({i.property or "?" for i in req}))
                    + f" (tables dated {report.checked_on}, not re-verified at runtime; no "
                      "rich result is promised)", GUIDE, page.rel)
    nap = run.rep.nap
    if not run.rep.schema["existing"] and (nap.get("phone") or nap.get("address")):
        run.add("local.schema.missing", ADVICE,
                "contact details appear on the site but no LocalBusiness markup does; see the "
                "proposal below, which is built only from real config/markup data", GUIDE)


# --- Google Business Profile (manual) ---------------------------------------------------------------

_GBP = (
    ("Claim and verify the profile",
     ("Do this in Google's own flow with your own account; verification cannot be done from "
      "a file or a tool."), GUIDE),
    ("Name matches the real-world name",
     ("Use the business name exactly as customers see it (signage, invoices). Do not add "
      "keywords or locations that are not part of the name. Compare with the name found "
      "above."), GUIDE),
    ("Primary category",
     ("Choose the one category that describes the main service; add secondary categories "
      "only where they are true."), GUIDE),
    ("Address or service area",
     ("Show an address only if customers can visit; otherwise set a service area. It must "
      "match the address above, written the same way."), CORR),
    ("Phone and website",
     ("The primary number and the website link should be the ones above and the page the "
      "link opens should show them."), CORR),
    ("Hours, including special hours",
     ("Keep regular and holiday hours equal to the hours on the site and in the markup."),
     GUIDE),
    ("Services, products and photos", "Add real services and photos of the real premises.",
     GUIDE),
    ("Reviews: ask, never buy or invent",
     ("Ask real customers for reviews and reply to them. Do not buy, trade, fabricate or "
      "selectively gate reviews, and do not mark up your own reviews of yourself on your "
      "site."), GUIDE),
    ("One landing page per location",
     ("A location page with the location's own NAP and genuinely local content, linked from "
      "the profile."), CORR),
    ("Re-check after any move or rename",
     ("Update the profile, the site, the markup and the directories together, then re-run "
      "this pack."), CORR),
)


def _checklist(run: _Run) -> None:
    for label, step, ev in _GBP:
        run.rep.checklist.append({
            "label": label, "step": step, "manual": True, "checked": False, "evidence": ev,
            "source": GBP_GUIDELINES_URL, "checkedOn": _UNVERIFIED})
    run.rep.checklist[0]["label"] = "Google Business Profile: " + run.rep.checklist[0]["label"]


def run_local(root) -> LocalReport:
    site = scan_site(root)
    run = _Run(site)
    _nap_check(run)
    _hours_check(run)
    _review_check(run)
    _existing_schema(run)
    _proposal(run)
    _checklist(run)
    run.rep.findings.sort(key=lambda f: (f.id, f.path or "", f.message))
    if not site.pages and not site.config:
        run.rep.notes.append("no pages or omnirank.config.json found under --root")
    return run.rep


__all__ = [
    "LocalReport",
    "PackError",
    "norm_address_tokens",
    "parse_hours",
    "phones_match",
    "run_local",
]
