"""Generators for the full schema.org catalog (spec section 6).

Same contract as :mod:`omnirank.schema.core`: a value reaches the output only through the
gate, so a missing value is a gap, never a guess. Sources, in priority order:

1. ``--data``: a JSON file of real records (``input:data:...``): catalog rows, events, jobs.
2. frontmatter keys named like the properties (``frontmatter:...``).
3. the page: schema.org microdata on visible elements, plus a few visible patterns
   (``<details>`` FAQs, an ordered list of steps, ``<video>``/``<audio>``/``<figure>``).
4. page/config facts (title, meta description, og:image, dates, the business address).

Content users cannot see is not marked up: properties flagged ``vis`` must appear in the
page's visible text, and types that describe page content (FAQPage, HowTo, QAPage,
DiscussionForumPosting, Quiz, Speakable) are refused without a rendered page.
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import replace

from bs4 import BeautifulSoup, Tag
from soupsieve.util import SelectorSyntaxError

from .catalog_specs import (
    CATALOG_TYPES,
    ENUMS,
    NESTED_ONLY,
    SPECS,
    C,
    P,
    Spec,
)
from .extract import (
    HIDDEN_CLASSES,
    OPACITY0,
    _absolute,
    _clean,
    _visible,
    parse_frontmatter,
)
from .gate import Fact, Gap, Gate
from .vocab import is_http_url, is_subtype, rating_problem

CONTEXT = "https://schema.org"
RICH_RESULTS_ENDED_NOTE = (
    "Google ended FAQ rich results on 7 May 2026 and HowTo rich results are gone. This "
    "markup is valid schema.org that describes the page's content structure; it does not "
    "make a rich result, ranking or AI citation more likely. Sources, checked on "
    "2026-11-29: "
    "https://developers.google.com/search/docs/appearance/structured-data/faqpage (FAQ), https://developers.google.com/search/blog/2023/08/howto-faq-changes (HowTo).")
NOT_VISIBLE = ("not found in the page's visible text; content users cannot see is never "
               "marked up")


def catalog_types() -> list[str]:
    return sorted(CATALOG_TYPES)


def norm(text: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", str(text))).strip().casefold()


# --- records ---------------------------------------------------------------------------
# A record is a nested dict whose leaves are Facts (lists of dicts for repeated nodes).


def _to_rec(obj, where: str):
    if isinstance(obj, dict):
        out = {}
        for key, value in obj.items():
            sub = _to_rec(value, f"{where}{key}" if where.endswith(":") else f"{where}.{key}")
            if sub is not None:
                out[str(key)] = sub
        return out or None
    if isinstance(obj, list):
        if obj and all(isinstance(i, dict) for i in obj):
            items = [_to_rec(i, f"{where}[{k}]") for k, i in enumerate(obj)]
            items = [i for i in items if i]
            return items or None
        scalars = [i for i in obj if isinstance(i, (str, int, float)) and not isinstance(i, bool)]
        return Fact(scalars, where) if scalars and len(scalars) == len(obj) else None
    if isinstance(obj, bool) or obj is None:
        return None
    if isinstance(obj, str) and not obj.strip():
        return None
    return Fact(obj.strip() if isinstance(obj, str) else obj, where)


def record_from_data(data: Mapping) -> dict:
    return _to_rec(dict(data), "input:data:") or {}


def record_from_frontmatter(text: str) -> dict:
    return _to_rec(parse_frontmatter(text), "frontmatter:") or {}


def merge_rec(*recs: Mapping) -> dict:
    """Deep merge; the first record that has a leaf (or a non-empty list) wins."""
    out: dict = {}
    for rec in recs:
        for key, value in (rec or {}).items():
            have = out.get(key)
            if have is None:
                out[key] = value
            elif isinstance(have, dict) and isinstance(value, dict):
                out[key] = merge_rec(have, value)
    return out


# --- html ------------------------------------------------------------------------------


def _hidden(el: Tag) -> bool:
    style = (el.get("style") or "").replace(" ", "").lower()
    classes = set(" ".join(el.get("class") or []).lower().split())
    return (el.has_attr("hidden") or el.get("aria-hidden") == "true"
            or "display:none" in style or "visibility:hidden" in style
            or bool(OPACITY0.search(style)) or bool(HIDDEN_CLASSES & classes))


def _clean_soup(html: str) -> BeautifulSoup:
    """The page with everything a user cannot read removed."""
    soup = BeautifulSoup(html, "lxml")
    for el in soup.find_all(["script", "style", "template", "noscript", "head", "textarea",
                             "select", "option", "datalist"]):
        el.decompose()
    for el in soup.select("svg title"):
        el.decompose()
    for el in list(soup.find_all(True)):
        if getattr(el, "decomposed", False) or el.attrs is None:
            continue
        if _hidden(el):
            el.decompose()
    return soup


def visible_text(html: str) -> str:
    return norm(_clean_soup(html).get_text(" "))


def visible_blocks(html: str) -> frozenset[str]:
    """Normalised text of every visible element: the units a whole answer can match."""
    return frozenset(t for el in _clean_soup(html).find_all(True)
                     if (t := norm(el.get_text(" "))))


def _has_token(text: str, needle: str) -> bool:
    """``needle`` occurs in ``text`` as whole words; a number is not part of a longer one."""
    if not needle:
        return False
    if re.fullmatch(r"-?[0-9]+(\.[0-9]+)?", needle):
        pattern = rf"(?<![0-9.,-]){re.escape(needle)}(?![0-9]|[.,][0-9])"
    else:
        pattern = rf"(?<!\w){re.escape(needle)}(?!\w)"
    return re.search(pattern, text) is not None


def _near(text: str, a: str, b: str, window: int = 600) -> bool:
    ia = [m.start() for m in re.finditer(re.escape(a), text)]
    ib = [m.start() for m in re.finditer(re.escape(b), text)]
    return any(abs(x - y) <= window for x in ia for y in ib)


def _itemtype_names(el: Tag) -> list[str]:
    return [t.rstrip("/").rsplit("/", 1)[-1] for t in (el.get("itemtype") or "").split()]


def _owned(el: Tag, scope: Tag) -> bool:
    for parent in el.parents:
        if parent is scope:
            return True
        if isinstance(parent, Tag) and parent.has_attr("itemscope"):
            return False
    return False


def _meta_ok(p: P) -> bool:
    return p.kind in ("enum", "duration") or p.name == "priceCurrency"


def _read(el: Tag, p: P, where: str) -> Fact | None:
    name = el.name
    if name in ("meta", "link") and not _meta_ok(p):
        return None
    if p.kind in ("url", "urls"):
        attr = ("href" if name in ("a", "link", "area") else
                "src" if name in ("img", "video", "audio", "source", "iframe") else None)
        raw = el.get(attr) if attr else None
        return Fact(raw, where) if raw and raw.strip() else None
    if name == "meta":
        raw = el.get("content")
    elif name == "link":
        raw = el.get("href")
    elif name == "time" and el.get("datetime"):
        raw = el.get("datetime")
    elif name in ("data", "meter") and el.get("value"):
        raw = el.get("value")
    elif p.kind in ("number", "int") and el.get("content"):
        raw = el.get("content")
    else:
        raw = _clean(el.get_text(" "))
    raw = _clean(raw) if isinstance(raw, str) else raw
    return Fact(raw, where) if raw else None


def _micro(scope_el: Tag, members: tuple, label: str, order: dict, base: str | None):
    props: dict[str, list[Tag]] = {}
    for el in scope_el.find_all(attrs={"itemprop": True}):
        if _owned(el, scope_el) and _visible(el):
            for name in el["itemprop"].split():
                props.setdefault(name, []).append(el)
    rec: dict = {}
    for m in members:
        els = props.get(m.name) or []
        if not els:
            continue
        if isinstance(m, P):
            facts = [replace(f, claim=f"html:element@{order.get(id(el), 0)}")
                     for el in els if (f := _read(
                         el, m, f"html:microdata {label}.{m.name}@{order.get(id(el), 0)}"))]
            if m.kind in ("texts", "urls") and facts:
                vals = [f.value for f in facts]
                rec[m.name] = Fact(
                    vals, facts[0].where if len(facts) == 1
                    else facts[0].where + "+" + str(len(facts) - 1) + " more",
                    "|".join(f.claim for f in facts))
            elif facts:
                rec[m.name] = facts[0]
        else:
            items = []
            for el in els:
                if el.has_attr("itemscope"):
                    sub = _micro(el, m.props, f"{label}.{m.name}", order, base)
                    if sub:
                        items.append(sub)
                elif m.scalar:
                    f = _read(el, P(m.scalar), f"html:microdata {label}.{m.name}"
                              f"@{order.get(id(el), 0)}")
                    if f:
                        items.append({m.scalar: replace(
                            f, claim=f"html:element@{order.get(id(el), 0)}")})
            if items:
                rec[m.name] = items if m.many else items[0]
    return rec


def _semantic(soup: BeautifulSoup, type_: str, base: str | None) -> dict:
    """Visible patterns that carry the facts of a few types without microdata."""
    rec: dict = {}
    if type_ == "FAQPage":
        pairs = []
        for i, d in enumerate(d for d in soup.find_all("details") if _visible(d)):
            summ = d.find("summary")
            if summ is None:
                continue
            q = _clean(summ.get_text(" "))
            a = _clean(" ".join(ch.get_text(" ") if isinstance(ch, Tag) else str(ch)
                                for ch in d.children if ch is not summ))
            if q and a:
                pairs.append({"name": Fact(q, f"html:details>summary@{i}"),
                              "acceptedAnswer": {"text": Fact(a, f"html:details@{i}")}})
        if not pairs:
            for i, dt in enumerate(t for t in soup.find_all("dt") if _visible(t)):
                dd = dt.find_next_sibling("dd")
                q, a = _clean(dt.get_text(" ")), _clean(dd.get_text(" ")) if dd else ""
                if q and a:
                    pairs.append({"name": Fact(q, f"html:dl>dt@{i}"),
                                  "acceptedAnswer": {"text": Fact(a, f"html:dl>dd@{i}")}})
        if pairs:
            rec["mainEntity"] = pairs
    elif type_ == "HowTo":
        for n, ol in enumerate(o for o in soup.find_all("ol") if _visible(o)):
            lis = [li for li in ol.find_all("li", recursive=False) if _clean(li.get_text(" "))]
            if len(lis) >= 2 and not (ol.get("aria-label") or "").lower().startswith("breadcrumb"):
                rec["step"] = [{"text": Fact(_clean(li.get_text(" ")), f"html:ol@{n}>li@{k}")}
                               for k, li in enumerate(lis)]
                break
    elif type_ == "VideoObject":
        video = next((v for v in soup.find_all("video") if _visible(v)), None)
        if video is not None:
            src = video.get("src") or next(
                (s.get("src") for s in video.find_all("source") if s.get("src")), None)
            if _absolute(base, src):
                rec["contentUrl"] = Fact(_absolute(base, src), "html:video[src]")
            if _absolute(base, video.get("poster")):
                rec["thumbnailUrl"] = Fact(_absolute(base, video.get("poster")),
                                           "html:video[poster]")
        frame = next((f for f in soup.find_all("iframe", src=True) if _visible(f)
                      and re.search(r"youtube|youtu\.be|vimeo", f["src"])), None)
        if frame is not None and _absolute(base, frame["src"]):
            rec["embedUrl"] = Fact(_absolute(base, frame["src"]), "html:iframe[src]")
    elif type_ == "AudioObject":
        audio = next((a for a in soup.find_all("audio") if _visible(a)), None)
        if audio is not None:
            src = audio.get("src") or next(
                (s.get("src") for s in audio.find_all("source") if s.get("src")), None)
            if _absolute(base, src):
                rec["contentUrl"] = Fact(_absolute(base, src), "html:audio[src]")
    elif type_ == "ImageObject":
        fig = next((f for f in soup.find_all("figure") if _visible(f) and f.find("img", src=True)),
                   None)
        if fig is not None:
            img = fig.find("img", src=True)
            if _absolute(base, img["src"]):
                rec["contentUrl"] = Fact(_absolute(base, img["src"]), "html:figure img[src]")
            cap = fig.find("figcaption")
            if cap is not None and _clean(cap.get_text(" ")):
                rec["caption"] = Fact(_clean(cap.get_text(" ")), "html:figure figcaption")
    return rec


def record_from_html(html: str, page_url: str | None, type_: str) -> dict:
    spec = SPECS.get(type_)
    if spec is None:
        return {}
    soup = BeautifulSoup(html, "lxml")
    order = {id(el): n for n, el in enumerate(soup.find_all(True))}
    rec: dict = {}
    for el in soup.find_all(attrs={"itemscope": True, "itemtype": True}):
        if not _visible(el):
            continue
        if any(is_subtype(n, type_) or n == type_ for n in _itemtype_names(el)):
            rec = _micro(el, spec.members, type_, order, page_url)
            break
    base = page_url
    rec = _absolutize_urls(rec, base)
    return merge_rec(rec, _semantic(soup, type_, base))


def _absolutize_urls(rec, base):
    if isinstance(rec, dict):
        return {k: _absolutize_urls(v, base) for k, v in rec.items()}
    if isinstance(rec, list):
        return [_absolutize_urls(v, base) for v in rec]
    if isinstance(rec, Fact) and rec.where.startswith("html:microdata") \
            and isinstance(rec.value, str) and not is_http_url(rec.value) and base:
        abs_ = _absolute(base, rec.value) if rec.value.startswith(("/", "./", "../")) else None
        return Fact(abs_, rec.where) if abs_ else rec
    return rec


# --- building --------------------------------------------------------------------------


class _Build:
    def __init__(self, spec: Spec, type_: str, facts: Mapping[str, Fact], rec: dict,
                 page_text: str | None, blocks: frozenset[str] | None = None):
        self.spec, self.type, self.f = spec, type_, dict(facts)
        self.rec, self.page_text, self.blocks = rec, page_text, blocks
        self.g = Gate(exclusive_html=True)
        self.unconfirmed: list[str] = []

    # facts the page/config offer as a fallback (a real source, never a default)
    def fb(self, key: str | None) -> Fact | None:
        if not key:
            return None
        if key in self.f:
            return self.f[key]
        base, _, leaf = key.rpartition(".")
        fact = self.f.get(base)
        if fact is not None and isinstance(fact.value, dict) and leaf in fact.value:
            return Fact(fact.value[leaf], fact.where)
        return None

    def _drop(self, prefix: str) -> None:
        for key in [k for k in self.g.sources
                    if k.startswith((prefix + ".", prefix + "["))]:
            self.g.sources.pop(key)
        for where, owner in list(self.g._claims.items()):
            if owner.startswith((prefix + ".", prefix + "[")):
                self.g._claims.pop(where)

    def _enum(self, label: str, p: P, fact: Fact) -> Fact | None:
        names, as_url = ENUMS[p.name]
        values = fact.value if isinstance(fact.value, list) else [fact.value]
        out = []
        for v in values:
            if not isinstance(v, str):
                self.g.gap(label, f"value from {fact.where} is not text", p.req)
                return None
            text = v.strip()
            m = re.match(r"^https?://schema\.org/(.+)$", text)
            if "://" in text and not m:
                self.g.gap(label, f"{text!r} from {fact.where} is not a schema.org URL", p.req)
                return None
            word = (m.group(1) if m else text).strip("/")
            hit = next((n for n in names if n.lower() == word.lower()), None)
            if hit is None:
                self.g.gap(label, f"{text!r} from {fact.where} is not one of "
                                  f"{', '.join(names)}", p.req)
                return None
            out.append(f"https://schema.org/{hit}" if as_url else hit)
        return replace(fact, value=out if isinstance(fact.value, list) else out[0])

    def _prop(self, node: dict, scope: str, path: str, p: P, fact: Fact | None) -> None:
        label = f"{scope}.{path}"
        kind = p.kind
        if fact is not None and kind == "enum":
            fact = self._enum(label, p, fact)
            if fact is None:
                return
            as_url = ENUMS[p.name][1]
            many = isinstance(fact.value, list)
            kind = ("urls" if as_url else "texts") if many else ("url" if as_url else "text")
        elif fact is not None and kind == "int" and isinstance(fact.value, str) \
                and fact.value.strip().isdigit() and fact.value.strip().isascii():
            fact = replace(fact, value=int(fact.value.strip()))
        if fact is not None and p.vis and not self._visible_ok(label, p, fact):
            return
        self.g.emit(node, scope, p.name, fact, path=path, required=p.req, kind=kind)

    def _visible_ok(self, label: str, p: P, fact: Fact) -> bool:
        if fact.where.startswith("html:"):
            return True  # read from a visible element of the page, so visible by construction
        if self.page_text is None:
            if p.vis == "strict":
                self.g.gap(label, "cannot confirm the text is visible: no rendered page was "
                                  "given (pass --page or --file <html>)", p.req)
                return False
            self.unconfirmed.append(label)
            return True
        values = fact.value if isinstance(fact.value, list) else [fact.value]
        for v in values:
            text = norm(v)
            if p.vis == "strict":
                found = text in self.blocks if self.blocks is not None else _has_token(
                    self.page_text, text)
                why = "is not the full text of any visible block of the page"
            else:
                found = _has_token(self.page_text, text)
                why = "was not found as a whole word or number in the page's visible text"
            if not found:
                self.g.gap(label, f"value from {fact.where} {why}; {NOT_VISIBLE}", p.req)
                return False
        return True

    def _review_near(self, node: dict, prefix: str) -> str | None:
        """A review read from input must show its author next to its rating and text."""
        if self.page_text is None:
            return None
        if all(w.startswith("html:") for k, w in self.g.sources.items()
               if k.startswith(prefix + ".")):
            return None
        author = norm((node.get("author") or {}).get("name", ""))
        if not author:
            return None
        parts = [norm(node["reviewBody"])] if node.get("reviewBody") else []
        parts.append(norm((node.get("reviewRating") or {}).get("ratingValue", "")))
        for part in parts:
            if part and not _near(self.page_text, author, part):
                return f"the author is not visible next to {part!r}"
        return None

    def members(self, node: dict, scope: str, prefix: str, members: tuple, rec: dict) -> None:
        for m in members:
            path = f"{prefix}{m.name}"
            if isinstance(m, P):
                fact = rec.get(m.name)
                fact = fact if isinstance(fact, Fact) else self.fb(m.fb)
                self._prop(node, scope, path, m, fact)
            else:
                self.child(node, scope, path, m, rec.get(m.name))

    def child(self, parent: dict, scope: str, path: str, c: C, value) -> None:
        items = value if isinstance(value, list) else ([] if value is None else [value])
        if not items and not c.many:
            items = [{}]  # a node can still be built from page/config fallbacks
        if not c.many:
            items = items[:1]
        built = []
        mark = len(self.g.omitted)
        for k, item in enumerate(items):
            here = f"{path}[{k}]" if c.many else path
            if isinstance(item, Fact):
                if not c.scalar:
                    self.g.gap(f"{scope}.{here}", f"value from {item.where} is not an object",
                               c.req)
                    continue
                item = {c.scalar: item}
            node: dict = {"@type": c.type}
            self.members(node, scope, f"{here}.", c.props, item)
            missing = [alt for alt in c.needs if not any(a in node for a in alt.split("|"))]
            if not missing and c.type in ("Rating", "AggregateRating") \
                    and (why := rating_problem(node)):
                missing = [f"a ratingValue in range ({why})"]
            if not missing and c.type == "Review" \
                    and (why := self._review_near(node, f"{scope}.{here}")):
                missing = [f"a visible review: {why}"]
            if len(node) == 1 or missing:
                self._drop(f"{scope}.{here}")
                if value is not None:
                    self.g.gap(f"{scope}.{here}", f"{c.type} left out: lacks "
                               f"{', '.join(missing) or 'any data'}", c.req)
                continue
            built.append(node)
        if built:
            parent[c.name] = built if c.many else built[0]
        elif value is None:
            del self.g.omitted[mark:]  # one gap for the absent node, not one per property
            self.g.gap(f"{scope}.{path}", "no value found on the page, in the data or "
                                          "in the config", c.req)


def _unknown_keys(raw, members: tuple, scope: str, path: str = "") -> list[Gap]:
    gaps: list[Gap] = []
    if not isinstance(raw, dict):
        return gaps
    by = {m.name: m for m in members}
    for key, value in raw.items():
        m = by.get(key)
        if m is None:
            gaps.append(Gap(f"{scope}.{path}{key}",
                            "--data key is not a property this generator reads; ignored"))
        elif isinstance(m, C):
            for k, item in enumerate(value if isinstance(value, list) else [value]):
                gaps += _unknown_keys(item, m.props, scope,
                                      f"{path}{key}{f'[{k}]' if isinstance(value, list) else ''}.")
    return gaps


def generate_catalog(type_: str, facts: Mapping[str, Fact] | None = None, *,
                     data: Mapping | None = None, records: tuple = (),
                     page_text: str | None = None, html: str | None = None,
                     page_blocks: frozenset[str] | None = None):
    """Build the JSON-LD for a catalog type. ``records`` are lower-priority sources
    (frontmatter, then page) and ``page_text`` is the page's visible text (normalised)."""
    from .core import SchemaResult

    spec = SPECS.get(type_)
    if spec is None:
        raise ValueError(f"unsupported catalog type {type_!r}; choose one of {catalog_types()}")
    facts = dict(facts or {})
    rec = merge_rec(record_from_data(data) if data else {}, *records)
    if page_text is not None:
        page_text = norm(page_text)
    if type_ == "Speakable":
        return _speakable(spec, facts, data or {}, html)
    b = _Build(spec, type_, facts, rec, page_text, page_blocks)
    notes = list(spec.notes)
    if spec.page_only and page_text is None:
        b.g.gap(type_, f"{type_} describes content that must be visible on the page, so it "
                       "is only produced from a rendered page (pass --page or --file <html>)",
                True)
        return SchemaResult({"@context": CONTEXT, "@graph": []}, b.g.omitted, b.g.sources,
                            notes, spec.evidence)
    node: dict = {"@type": type_}
    b.members(node, type_, "", spec.members, rec)
    if type_ == "Review" and (why := b._review_near(node, "Review")):
        b.g.gap("Review", f"review not emitted: {why}", True)
        node.pop("reviewRating", None)
    missing = [i for i in spec.ident if i not in node]
    if missing:
        b.g.gap(type_, f"nothing emitted: {', '.join(missing)} not found, so there is no "
                       "entity to describe", True)
        graph: list = []
        b.g.sources.clear()
    else:
        page = facts.get("page.url")
        if page and is_http_url(page.value):
            node = {"@type": type_, "@id": f"{page.value.split('#')[0]}#{type_.lower()}",
                    **{k: v for k, v in node.items() if k != "@type"}}
        graph = [node]
    gaps = b.g.omitted + _unknown_keys(data, spec.members, type_)
    kept = [lab for lab in dict.fromkeys(b.unconfirmed) if lab in b.g.sources]
    if kept:
        notes.append("Visibility not confirmed: no rendered page was given, so these prices, "
                     "ratings, reviews and texts were not checked against what users can "
                     "see: " + ", ".join(kept))
    return SchemaResult({"@context": CONTEXT, "@graph": graph}, gaps, b.g.sources, notes,
                        spec.evidence)


def _speakable(spec: Spec, facts: Mapping[str, Fact], data: Mapping, html: str | None):
    from .core import SchemaResult

    g = Gate()
    notes = list(spec.notes)
    page = facts.get("page.url")
    selectors = data.get("cssSelector") if isinstance(data, Mapping) else None
    if isinstance(selectors, str):
        selectors = [selectors]
    if html is None:
        g.gap("Speakable", "Speakable marks passages on a rendered page: pass --page or "
                           "--file <html>", True)
    elif not isinstance(selectors, list) or not selectors:
        g.gap("Speakable.speakable.cssSelector",
              "no cssSelector in --data; OmniRank never picks passages for you", True)
    elif page is None:
        g.gap("Speakable.url", "no page URL (canonical link or --page) for the WebPage", True)
    else:
        soup = BeautifulSoup(html, "lxml")
        keep = []
        for sel in selectors:
            try:
                hits = [el for el in soup.select(str(sel)) if _visible(el)]
            except (ValueError, SyntaxError, SelectorSyntaxError):
                g.gap("Speakable.speakable.cssSelector", f"{sel!r} is not a valid CSS selector")
                continue
            if hits:
                keep.append(str(sel))
            else:
                g.gap("Speakable.speakable.cssSelector",
                      f"{sel!r} matches no visible element on the page; left out")
        if keep:
            node: dict = {"@type": "WebPage"}
            if g.emit(node, "Speakable", "url", page, kind="url", required=True):
                node["@id"] = page.value.split("#")[0] + "#webpage"
                node["speakable"] = {"@type": "SpeakableSpecification", "cssSelector": keep}
                g.sources["Speakable.speakable.cssSelector"] = "input:data:cssSelector"
                return SchemaResult({"@context": CONTEXT, "@graph": [node]}, g.omitted,
                                    g.sources, notes, spec.evidence)
        else:
            g.gap("Speakable", "no selector matched visible content; nothing emitted", True)
    return SchemaResult({"@context": CONTEXT, "@graph": []}, g.omitted, g.sources, notes,
                        spec.evidence)


def generate_from_sources(type_: str, *, html: str | None = None,
                          frontmatter: str | None = None, data: Mapping | None = None,
                          page_url: str | None = None,
                          config_facts: Mapping[str, Fact] | None = None):
    """The path the CLI takes: read every source, then build. Page facts beat config."""
    from .extract import facts_from_frontmatter, facts_from_html, merge_facts

    layers, records = [], []
    if frontmatter is not None:
        layers.append(facts_from_frontmatter(frontmatter))
        records.append(record_from_frontmatter(frontmatter))
    if html is not None:
        layers.append(facts_from_html(html, page_url))
    facts = merge_facts(*layers, config_facts or {})
    page_text = blocks = None
    if html is not None:
        page_text, blocks = visible_text(html), visible_blocks(html)
        url = facts["page.url"].value if "page.url" in facts else page_url
        records.append(record_from_html(html, url, type_))
    return generate_catalog(type_, facts, data=data, records=tuple(records),
                            page_text=page_text, html=html, page_blocks=blocks)


# --- catalog listing ---------------------------------------------------------------------


def listing() -> list[dict]:
    """Every generator type with its evidence tag and eligibility status."""
    from .core import TYPES as CORE_TYPES
    from .validate import ELIGIBILITY, ELIGIBILITY_CHECKED_ON, ELIGIBILITY_RETIRED

    rows = []
    for t in sorted(set(CORE_TYPES) | CATALOG_TYPES):
        spec = SPECS.get(t)
        if t in ELIGIBILITY_RETIRED:
            elig = (f"rich result retired (checked_on {ELIGIBILITY_CHECKED_ON}, "
                    f"{ELIGIBILITY_RETIRED[t]})")
        elif t in ("FAQPage", "HowTo"):
            elig = "rich results ended; content structure only"
        elif t == "Speakable":
            elig = "not tabulated (beta, English/US only)"
        else:
            from .vocab import ancestors
            key = next((c for c in ancestors(t) if c in ELIGIBILITY or c == "BreadcrumbList"),
                       None)
            elig = (f"tabulated, checked on {ELIGIBILITY_CHECKED_ON}" if key
                    else "not tabulated")
        rows.append({"type": t, "evidence": spec.evidence if spec else "[standard]",
                     "eligibility": elig, "via": "catalog" if spec else "core"})
    for t, parents in sorted(NESTED_ONLY.items()):
        rows.append({"type": t, "evidence": "[standard]",
                     "eligibility": "checked as part of its parent",
                     "via": f"nested in {parents}"})
    return rows



def all_types() -> set[str]:
    from .core import TYPES as CORE_TYPES
    return set(CORE_TYPES) | CATALOG_TYPES
