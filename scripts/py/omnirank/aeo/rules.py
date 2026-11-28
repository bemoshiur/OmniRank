"""The twelve on-page rules (spec section 7). Each rule is a function `Ctx -> [Finding]`.

Hard rule: a rule may MOVE, TRIM or RESTATE text that is already on the page and may
insert an `<!-- OMNIRANK-TODO: ... -->` comment. It never writes a new sentence, a
number, a date or a name. When an edit would need one, the rule emits a TODO instead.
A rule also refuses to edit a paragraph that contains inline markup (a link, emphasis)
because rewriting its text would silently drop the markup; those findings carry no diff.
"""
from __future__ import annotations

import html as htmllib
import itertools
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date

from bs4 import Comment, Tag
from bs4.element import PreformattedString

from ..bands import DEFAULT_BAND, Band, measure, script_of
from ..schema.extract import _visible as tag_visible
from .extract import (
    HEADINGS,
    NOT_CONTENT,
    Page,
    Section,
    Source,
    Span,
    clean,
    is_plain,
    is_question,
    jsonld_types,
    parse_date,
    sentences,
    to_ascii_digits,
    visible_text,
)

CORRELATIONAL = "[correlational]"
EXPERIMENTAL = "[experimental]"
GUIDELINE = "[guideline]"
STANDARD = "[standard]"

_NO_CAUSE = ("Treat the evidence tag as the limit of the evidence: OmniRank does not claim "
             "this change causes citations or rankings.")


@dataclass(frozen=True)
class Edit:
    start: int
    end: int
    text: str


@dataclass(frozen=True)
class Finding:
    id: str
    rule: int
    severity: str
    evidence: str
    message: str
    line: int | None = None
    heading: str = ""
    before: str | None = None
    after: str | None = None
    todo: str | None = None
    edits: tuple[Edit, ...] = ()
    note: str = field(default="", compare=False)

    @property
    def has_edit(self) -> bool:
        return bool(self.edits)


def band_for(lang: str | None) -> Band:
    """40-60 words, or 80-200 characters for scripts with no word separator."""
    return Band("chars", 80, 200) if script_of(lang) == "cjk" else DEFAULT_BAND


@dataclass
class Ctx:
    page: Page
    src: Source
    band: Band
    as_of: date
    nl: str = "\n"

    @property
    def entity(self) -> str | None:
        return self.page.entity


# --- shared helpers -----------------------------------------------------------------------


def esc(text: str) -> str:
    return htmllib.escape(text, quote=False)


def todo_comment(rule_id: str, text: str) -> str:
    safe = text.replace("--", "-").replace(">", "")
    return f"<!-- OMNIRANK-TODO: [{rule_id}] {safe} -->"


def acknowledged(tag: Tag, rule_id: str) -> bool:
    """True when a TODO for `rule_id` already follows `tag`: the author has been told."""
    marker = f"OMNIRANK-TODO: [{rule_id}]"
    for sibling in tag.next_siblings:
        if isinstance(sibling, Comment):
            if marker in sibling:
                return True
        elif isinstance(sibling, Tag) or str(sibling).strip():
            return False
    return False


def line_of(ctx: Ctx, tag: Tag) -> int | None:
    offset = ctx.src.offset(tag)
    return ctx.src.line_at(offset) if offset is not None else None


def todo_after(ctx: Ctx, anchor: Tag, rule_id: str, text: str) -> tuple[str, tuple[Edit, ...]]:
    comment = todo_comment(rule_id, text)
    span = ctx.src.span(anchor)
    if span is None:
        return comment, ()
    indent = ctx.src.indent_at(span.start)
    return comment, (Edit(span.end, span.end, f"{ctx.nl}{indent}{comment}"),)


def _replace_inner(ctx: Ctx, tag: Tag, text: str) -> Edit | None:
    span = ctx.src.span(tag)
    if span is None or not is_plain(tag):
        return None
    return Edit(span.open_end, span.close_start, esc(text))


def _open_tag(ctx: Ctx, span: Span) -> str:
    return ctx.src.text[span.start:span.open_end]


def _delete(ctx: Ctx, span: Span) -> Edit:
    """Delete an element and, when it sits alone on its line, the line's whitespace."""
    text = ctx.src.text
    start, end = span.start, span.end
    line_start = text.rfind("\n", 0, start) + 1
    if not text[line_start:start].strip():
        start = line_start
        if text[end:end + 2] == "\r\n":
            end += 2
        elif text[end:end + 1] == "\n":
            end += 1
    return Edit(start, end, "")


def _size(text: str, band: Band) -> int:
    return measure(text, band)


# --- rule 1: BLUF -----------------------------------------------------------------------------

_DEFINES_EN = r"(?:is|are|was|were|refers to|means)\b"
_DEFINES_BN = r"(?:হলো|হল|হচ্ছে|বলতে)"


def defines(sentence: str, entity: str) -> bool:
    s, e = clean(sentence).casefold(), re.escape(entity.casefold())
    return bool(re.match(rf"(?:the |an? )?{e}\s+{_DEFINES_EN}", s)
                or re.match(rf"{e}\s*(?:\([^)]*\))?\s*{_DEFINES_BN}", s))


def _bluf_sections(ctx: Ctx) -> list[Section]:
    out, seen_h1 = [], False
    for sec in ctx.page.sections:
        if sec.level == 1 and not seen_h1:
            seen_h1 = True
            out.append(sec)
        elif sec.level in (2, 3) and is_question(visible_text(sec.heading)):
            out.append(sec)
    return out


_META_CLASS = {"byline", "author", "meta", "date", "posted", "updated", "published", "dateline"}
_META_TEXT = re.compile(
    r"^(by|written by|author|posted|published|updated|last updated)\b|^(লেখক|লিখেছেন)", re.IGNORECASE)


def _is_meta_paragraph(para: Tag) -> bool:
    """A byline or date line: it sits under the H1 but is not the answer."""
    text = visible_text(para)
    if len(text.split()) > 15:
        return False
    return bool(_META_CLASS & {c.lower() for c in para.get("class") or []}
                or _META_TEXT.match(text))


def _answer_paragraphs(sec: Section) -> list[Tag]:
    paras = sec.lead_paragraphs()
    while paras and _is_meta_paragraph(paras[0]):
        paras = paras[1:]
    return paras


def bluf(ctx: Ctx) -> list[Finding]:
    findings = []
    for sec in _bluf_sections(ctx):
        paras = _answer_paragraphs(sec)
        if not paras:
            continue
        head = visible_text(sec.heading)
        first = visible_text(paras[0])
        size = _size(first, ctx.band)
        if ctx.band.contains(size) or acknowledged(sec.heading, "aeo.bluf"):
            continue
        findings.append(_bluf_one(ctx, sec, paras, head, first, size))
    return findings


_DEPENDENT_START = re.compile(
    r"^(however|but|also|it|this|these|they|that|those|such|then|moreover|furthermore|"
    r"additionally|instead|thus|so|and|এটি|এটা|এগুলো|এগুলি|তারা|ইহা|তবে|কিন্তু|এছাড়াও|এছাড়া)\b"
    r"|^(এটি|এটা|এগুলো|এগুলি|তারা|ইহা|তবে|কিন্তু|এছাড়াও|এছাড়া)(?=\s|$)", re.IGNORECASE)
_POINTS_ELSEWHERE = re.compile(
    r"\b(above|below|this section|previous|previously|following|mentioned|earlier|later)\b"
    r"|উপরে|নিচে|পূর্বে|আগে", re.IGNORECASE)
_QUALIFIER = re.compile(
    r"\b(only|legacy|deprecated|discontinued|note|notes|applies to|apply to|does not apply|"
    r"do not apply|except|unless|as of|since|until|version|v\d+|\d+\.x|beta|experimental|"
    r"this (page|section|article)|not supported)\b|শুধু|কেবল|ব্যতীত|ছাড়া", re.IGNORECASE)


def _unsafe_cut(pool: list[tuple[int, str]], chosen: int) -> str | None:
    """Why the first `chosen+1` sentences cannot stand alone as the answer, or None. The
    answer is always a PREFIX of the existing sentences in their original order; it is
    refused when it would lean on, or be qualified by, a sentence it leaves behind."""
    answer = [s for _, s in pool[:chosen + 1]]
    left = [s for _, s in pool[chosen + 1:]]
    for sentence in (answer[0], answer[-1]):
        if _DEPENDENT_START.match(sentence):
            return f"the answer would start or end on {sentence.split()[0]!r}, which leans on a neighbouring sentence"
    if any(_POINTS_ELSEWHERE.search(s) for s in answer):
        return "a sentence in the answer points at text elsewhere (above, below, previous, following)"
    if left and _DEPENDENT_START.match(left[0]):
        return f"the next sentence starts with {left[0].split()[0]!r} and would be separated from what it refers to"
    if any(_QUALIFIER.search(s) for s in left):
        return "a sentence that would be left behind scopes or qualifies the answer (only, legacy, except, unless, version...)"
    return None


def _bluf_one(ctx: Ctx, sec: Section, paras: list[Tag], head: str, first: str,
              size: int) -> Finding:
    unit = "words" if ctx.band.unit == "words" else "characters"
    pool = [(i, s) for i, p in enumerate(paras) for s in sentences(visible_text(p))]
    chosen, total = None, 0
    for j in range(len(pool)):
        total += _size(pool[j][1], ctx.band)
        if ctx.band.contains(total):
            chosen = j
            break
        if total > ctx.band.maximum:
            break
    base = {"rule": 1, "severity": "warning", "evidence": EXPERIMENTAL, "heading": head,
            "line": line_of(ctx, paras[0]), "before": first}
    where = f"the first paragraph under {head!r} has {size} {unit}"
    defined = ctx.entity and sec.level == 1 and next(
        (k for k, (_, s) in enumerate(pool) if defines(s, ctx.entity)), 0)
    if defined:
        todo, edits = todo_after(ctx, sec.heading, "aeo.bluf", (
            f"the definition of {ctx.entity!r} is sentence {defined + 1} of the opening; put "
            "it first by hand and check the sentences before it still make sense. OmniRank "
            "does not reorder text."))
        return Finding(id="aeo.bluf.buried", todo=todo, edits=edits, message=(
            f"{where}, outside {ctx.band.describe()}, and the definition of {ctx.entity!r} "
            f"comes after it. Answer-first is a writing convention, not a proven citation "
            f"lever; moving a sentence can change what its neighbours mean, so OmniRank "
            f"does not reorder. {_NO_CAUSE}"), **base)
    if chosen is None:
        if total < ctx.band.minimum:
            text = (f"{where}; target {ctx.band.describe()}, and the page has no more text "
                    "under this heading to build a direct answer from. Write the answer "
                    "from facts you can source.")
            todo, edits = todo_after(ctx, sec.heading, "aeo.bluf", text)
            return Finding(id="aeo.bluf.length", todo=todo, edits=edits, message=(
                f"{where}, below {ctx.band.describe()}. Answer-first is a writing "
                f"convention, not a proven citation lever. {_NO_CAUSE}"), **base)
        return Finding(id="aeo.bluf.length", message=(
            f"{where}; no run of whole sentences fits {ctx.band.describe()}. Rewrite the "
            f"opening by hand. {_NO_CAUSE}"), **base)
    reason = _unsafe_cut(pool, chosen)
    if reason:
        todo, edits = todo_after(ctx, sec.heading, "aeo.bluf", (
            f"{where}; target {ctx.band.describe()}. OmniRank did not trim it because "
            f"{reason}. Rewrite the opening by hand."))
        return Finding(id="aeo.bluf.length", todo=todo, edits=edits, message=(
            f"{where}, outside {ctx.band.describe()}. No safe whole-sentence cut exists: "
            f"{reason}. {_NO_CAUSE}"), **base)
    edits = _bluf_edits(ctx, paras, pool, 0, chosen)
    answer = " ".join(s for _, s in pool[:chosen + 1])
    return Finding(id="aeo.bluf.length", after=answer, edits=edits, message=(
        f"{where}, outside {ctx.band.describe()}. Using the first whole sentences, in their "
        f"original order, that fit {ctx.band.describe()}; the rest is kept right after. "
        f"{_NO_CAUSE}"), **base)


def _bluf_edits(ctx: Ctx, paras: list[Tag], pool: list[tuple[int, str]], start: int,
                chosen: int) -> tuple[Edit, ...]:
    selected = set(range(start, chosen + 1))
    touched = {pool[k][0] for k in selected} | {0}
    spans = {}
    for i in touched:
        span = ctx.src.span(paras[i])
        if span is None or not is_plain(paras[i]):
            return ()                                   # inline markup / unverifiable: no diff
        spans[i] = span
    answer = " ".join(pool[k][1] for k in sorted(selected))
    edits = []
    for i in sorted(touched):
        rest = " ".join(s for k, (pi, s) in enumerate(pool) if pi == i and k not in selected)
        open_tag = _open_tag(ctx, spans[i])
        indent = ctx.src.indent_at(spans[i].start)
        if i == 0:
            new = f"{open_tag}{esc(answer)}</{paras[0].name}>"
            if rest:
                new += f"{ctx.nl}{indent}{open_tag}{esc(rest)}</{paras[0].name}>"
            edits.append(Edit(spans[i].start, spans[i].end, new))
        elif rest:
            edits.append(Edit(spans[i].start, spans[i].end,
                              f"{open_tag}{esc(rest)}</{paras[i].name}>"))
        else:
            edits.append(_delete(ctx, spans[i]))
    return tuple(edits)


# --- rule 6: definition sentences ---------------------------------------------------------------


def definition(ctx: Ctx) -> list[Finding]:
    page = ctx.page
    if page.intent != "define" or not ctx.entity or page.h1 is None:
        return []
    h1_section = next(s for s in page.sections if s.heading is page.h1)
    lead = [s for p in h1_section.lead_paragraphs() for s in sentences(visible_text(p))]
    if any(defines(s, ctx.entity) for s in lead) or acknowledged(page.h1, "aeo.definition"):
        return []
    for sec in page.sections:
        for block in sec.blocks:
            if block.name == "p" and any(defines(s, ctx.entity)
                                          for s in sentences(visible_text(block))):
                return [Finding(
                    id="aeo.definition.later", rule=6, severity="warning",
                    evidence=EXPERIMENTAL, heading=visible_text(page.h1),
                    line=line_of(ctx, block), before=visible_text(block),
                    message=(f"The definition of {ctx.entity!r} is under "
                             f"{visible_text(sec.heading)!r}, not under the H1. Move it up "
                             f"by hand. {_NO_CAUSE}"))]
    text = (f"this page is about {ctx.entity!r} but no sentence defines it. Add one "
            f"sentence of the form '{ctx.entity} is ...' (what category it belongs to and "
            "what it does) from facts you can source.")
    todo, edits = todo_after(ctx, page.h1, "aeo.definition", text)
    return [Finding(
        id="aeo.definition.missing", rule=6, severity="warning", evidence=EXPERIMENTAL,
        heading=visible_text(page.h1), line=line_of(ctx, page.h1), todo=todo, edits=edits,
        message=(f"Entity page for {ctx.entity!r} has no definition sentence. OmniRank "
                 f"will not write one. {_NO_CAUSE}"))]


# --- rule 2: question-shaped headings -------------------------------------------------------------

MAX_QUESTION_WORDS = 20


def _max_questions(n: int) -> int:
    """At least a third of the H2/H3 stay statements: never turn every heading into a
    question."""
    return max(1, (2 * n) // 3)


def question_headings(ctx: Ctx) -> list[Finding]:
    secs = [s for s in ctx.page.sections if s.level in (2, 3)]
    n = len(secs)
    if n < 2:
        return []
    asked = sum(1 for s in secs if is_question(visible_text(s.heading)))
    if n >= 3 and asked == n:
        return [Finding(
            id="aeo.question-heading.all", rule=2, severity="info", evidence=EXPERIMENTAL,
            heading=visible_text(secs[0].heading), line=line_of(ctx, secs[0].heading),
            message=("Every H2/H3 is a question. Keep some headings as statements; "
                     f"question headings belong where readers actually ask. {_NO_CAUSE}"))]
    findings = []
    for sec in secs:
        if asked >= _max_questions(n):
            break
        head = visible_text(sec.heading)
        paras = sec.lead_paragraphs()
        if is_question(head) or not paras:
            continue
        sents = sentences(visible_text(paras[0]))
        if not sents or not sents[0].endswith(("?", "？")) \
                or len(sents[0].split()) > MAX_QUESTION_WORDS \
                or not _fits_heading(head, sents[0]):
            continue
        findings.append(_convert(ctx, sec, paras[0], head, sents))
        asked += 1
    return findings


_CTA = re.compile(
    r"\b(want to|ready to|interested|learn more|get started|sign up|contact|looking for|"
    r"need help|any questions|curious|why wait)\b", re.IGNORECASE)
_SECOND_PERSON = re.compile(r"\b(you|your|yours|you're|we|our|ours|us)\b", re.IGNORECASE)
_PUNCT = ".,;:!?()\"'\u201c\u201d?"
_FILLER = {"the", "and", "for", "how", "what", "why", "who", "when", "where", "which", "with",
           "about", "does", "are", "you", "your", "can", "should", "will", "that", "this"}


def _content_words(text: str) -> set[str]:
    out = set()
    for word in text.casefold().split():
        word = word.strip(_PUNCT)
        word = word[:-1] if word.endswith("s") and word.isascii() else word
        if len(word) > 2 and word not in _FILLER:
            out.add(word)
    return out


def _fits_heading(head: str, question: str) -> bool:
    """The question may replace the heading only if it keeps EVERY content word of the
    heading and is a real question, not a call to action or a second-person hook."""
    words = _content_words(head)
    return (not _CTA.search(question) and not _SECOND_PERSON.search(question)
            and bool(words) and words <= _content_words(question))


def _convert(ctx: Ctx, sec: Section, para: Tag, head: str, sents: list[str]) -> Finding:
    question, rest = sents[0], " ".join(sents[1:])
    edits: tuple[Edit, ...] = ()
    h_edit = _replace_inner(ctx, sec.heading, question)
    span = ctx.src.span(para)
    if h_edit and span and is_plain(para):
        p_edit = (Edit(span.open_end, span.close_start, esc(rest)) if rest
                  else _delete(ctx, span))
        edits = (h_edit, p_edit)
    return Finding(
        id="aeo.question-heading.convert", rule=2, severity="info", evidence=EXPERIMENTAL,
        heading=head, line=line_of(ctx, sec.heading), before=head, after=question,
        edits=edits, message=(
            f"The section under {head!r} already opens by asking {question!r}. Using that "
            f"question as the heading (the sentence moves, nothing is added). {_NO_CAUSE}"))


# --- rule 3: passage self-sufficiency --------------------------------------------------------------

_PRONOUN_START = re.compile(
    r"^(it|this|that|they|these|those|he|she)\b|^(এটি|এটা|এগুলো|এগুলি|তারা|ইহা)(?=\s|$)",
    re.IGNORECASE)
MIN_PASSAGE_WORDS = 8


def _content_paragraphs(ctx: Ctx) -> list[Tag]:
    return [b for s in ctx.page.sections for b in s.blocks if b.name == "p"]


def passage(ctx: Ctx) -> list[Finding]:
    """Flag-only. Which noun a pronoun stands for is not something the page's text
    reliably says (the entity of the H1 is often NOT the referent), so the tool never
    substitutes a name. It reports the sentence and leaves a TODO for the author."""
    findings = []
    for para in _content_paragraphs(ctx):
        text = visible_text(para)
        sents = sentences(text)
        if not sents or len(text.split()) < MIN_PASSAGE_WORDS \
                or not _PRONOUN_START.match(sents[0]) or acknowledged(para, "aeo.passage"):
            continue
        first = sents[0]
        word = first.split()[0]
        todo, edits = todo_after(ctx, para, "aeo.passage", (
            f"the first sentence opens with \"{word}\"; rewrite it so this passage names "
            "its own subject. OmniRank does not choose the name."))
        findings.append(Finding(
            id="aeo.passage.pronoun", rule=3, severity="info", evidence=EXPERIMENTAL,
            line=line_of(ctx, para), before=first, todo=todo, edits=edits,
            message=("A passage may be lifted on its own, so it should name its subject; "
                     f"this one opens with {word!r}. OmniRank does not guess what the "
                     f"pronoun refers to. {_NO_CAUSE}")))
    return findings


# --- rule 4: facts with units, dates and sources -----------------------------------------------------

_STAT = re.compile(
    r"\d[\d,.]*\s*(?:%|percent\b|per cent\b|million\b|billion\b|trillion\b|শতাংশ|কোটি|লক্ষ|লাখ)"
    r"|[$€£৳]\s*\d|\d[\d,.]*\s*(?:USD|EUR|GBP|BDT)\b", re.IGNORECASE)
_SOURCE_CUE = re.compile(
    r"according to|\bsources?\b|\bsurvey|\bstudy\b|\bstudies\b|reported by|\bcited\b"
    r"|\(\s*[A-Z][^)]{0,60}\d{4}\s*\)|অনুযায়ী|সূত্র|জরিপ|গবেষণা", re.IGNORECASE)


def _has_source(tag: Tag) -> bool:
    if any(tag_visible(c) for c in tag.find_all("cite")) or any(
            tag_visible(a) for a in tag.find_all("a", href=re.compile(r"^https?://", re.IGNORECASE))):
        return True
    return bool(_SOURCE_CUE.search(visible_text(tag)))


def facts(ctx: Ctx) -> list[Finding]:
    findings = []
    seen: set[int] = set()
    for tag in ctx.page.scope.find_all(["p", "li"]):
        if id(tag) in seen or not visible_text(tag) or not _in_content(ctx, tag):
            continue
        seen.add(id(tag))
        claim = next((s for s in sentences(visible_text(tag)) if _STAT.search(s)), None)
        if claim is None or _has_source(tag) or acknowledged(tag, "aeo.facts"):
            continue
        todo, edits = todo_after(ctx, tag, "aeo.facts", (
            f"cite a source and the date or period for the figure in \"{claim}\", or "
            "remove the figure. OmniRank does not add or estimate statistics."))
        findings.append(Finding(
            id="aeo.facts.unsourced", rule=4, severity="warning", evidence=GUIDELINE,
            line=line_of(ctx, tag), before=claim, todo=todo, edits=edits,
            message=("A numeric claim has no cited source on the page. Add the source and "
                     "its date or period; the tool never supplies a figure or a source.")))
    return findings


def _in_content(ctx: Ctx, tag: Tag) -> bool:
    return tag_visible(tag) and not tag.find_parent(NOT_CONTENT)


# --- rule 5: lists and tables -----------------------------------------------------------------------

_NUMBERED = re.compile(r"^(\d+)[.)।]\s+(.*)$", re.DOTALL)
_BULLET = re.compile(r"^[-•*–—·]\s+(.*)$", re.DOTALL)
_TABLE_IMG = re.compile(r"table|comparison|matrix|chart|pricing", re.IGNORECASE)


def lists_tables(ctx: Ctx) -> list[Finding]:
    return [*_table_headers(ctx), *_pseudo_lists(ctx), *_table_gaps(ctx)]


def _table_headers(ctx: Ctx) -> list[Finding]:
    out = []
    for table in ctx.page.scope.find_all("table"):
        if not _in_content(ctx, table) or table.find("th") or table.find("table"):
            continue
        rows = table.find_all("tr")
        cells = rows[0].find_all("td", recursive=False) if rows else []
        labels_only = all(visible_text(c) and not re.search(r"\d", visible_text(c))
                          and len(visible_text(c).split()) <= 4 for c in cells)
        if len(rows) < 2 or len(cells) < 2 or not labels_only \
                or any(c.get("scope") for c in cells):
            continue                # a first row with numbers is data, not column labels
        edits = []
        for cell in cells:
            span = ctx.src.span(cell)
            if span is None:
                edits = []
                break
            edits += [Edit(span.start, span.start + 3, '<th scope="col"'),
                      Edit(span.close_start, span.end, "</th>")]
        labels = " | ".join(visible_text(c) for c in cells)
        out.append(Finding(
            id="aeo.table.header", rule=5, severity="warning", evidence=STANDARD,
            line=line_of(ctx, table), before=labels, after=labels if edits else None,
            edits=tuple(edits), message=(
                "A data table has no header cells (<th>), so a parser cannot tell labels "
                "from values. Marking the first row as column headers; no text changes.")))
    return out


def _marked(block: Tag | None) -> bool:
    if block is None or block.name != "p" or not is_plain(block):
        return False
    text = visible_text(block)
    return bool(_NUMBERED.match(text) or _BULLET.match(text))


def _pseudo_lists(ctx: Ctx) -> list[Finding]:
    out = []
    for sec in ctx.page.sections:
        run: list[Tag] = []
        for block in [*sec.blocks, None]:
            if _marked(block) and (not run or run[-1].find_next_sibling() is block):
                run.append(block)
                continue
            out += _list_from_run(ctx, run)
            run = [block] if _marked(block) else []
    return out


def _list_from_run(ctx: Ctx, run: list[Tag]) -> list[Finding]:
    if len(run) < 3:
        return []
    texts = [visible_text(p) for p in run]
    nums = [_NUMBERED.match(x) for x in texts]
    bullets = [_BULLET.match(x) for x in texts]
    if all(nums) and [int(to_ascii_digits(m.group(1))) for m in nums] == list(range(1, len(run) + 1)):
        items, tag = [m.group(2).strip() for m in nums], "ol"
    elif all(bullets):
        items, tag = [m.group(1).strip() for m in bullets], "ul"
    else:
        return []
    if not all(items):
        return []
    spans = [ctx.src.span(p) for p in run]
    edits: tuple[Edit, ...] = ()
    if all(spans) and all(_open_tag(ctx, s) == "<p>" for s in spans):
        indent = ctx.src.indent_at(spans[0].start)
        body = "".join(f"{ctx.nl}{indent}<li>{esc(i)}</li>" for i in items)
        edits = (Edit(spans[0].start, spans[-1].end, f"<{tag}>{body}{ctx.nl}{indent}</{tag}>"),)
    return [Finding(
        id="aeo.list.markup", rule=5, severity="warning", evidence=GUIDELINE,
        line=line_of(ctx, run[0]), before=" / ".join(texts), after=" / ".join(items),
        edits=edits, message=(
            "Consecutive paragraphs are typed as a list (numbers or dashes) instead of "
            "using <ol>/<ul>. Real list markup is what a parser reads as steps or items; "
            "the words stay the same, only the markers are dropped."))]


def _table_gaps(ctx: Ctx) -> list[Finding]:
    scope = ctx.page.scope
    if scope.find("table"):
        return []
    for img in scope.find_all("img"):
        label = f"{img.get('alt') or ''} {img.get('src') or ''}"
        if _in_content(ctx, img) and _TABLE_IMG.search(label):
            return [Finding(
                id="aeo.table.image", rule=5, severity="warning", evidence=GUIDELINE,
                line=line_of(ctx, img), before=clean(label),
                message=("This looks like a table or chart delivered as an image. Text in "
                         "an image cannot be quoted; publish the same data as a real "
                         "<table> with <th> cells."))]
    if ctx.page.intent == "compare":
        return [Finding(
            id="aeo.table.missing", rule=5, severity="info", evidence=GUIDELINE,
            line=line_of(ctx, ctx.page.h1) if ctx.page.h1 else None,
            message=("A comparison page has no <table>. Present the facts already on the "
                     "page as a table with <th> cells; OmniRank will not invent the cells."))]
    return []


# --- rule 7: entity consistency ----------------------------------------------------------------------


def _norm(text: str) -> str:
    return "".join(c for c in text.casefold() if unicodedata.category(c)[0] in "LMN")


def _page_text(ctx: Ctx) -> str:
    parts = [visible_text(t) for t in ctx.page.scope.find_all(["p", "li", *HEADINGS, "td", "th"])
             if _in_content(ctx, t) and not t.find_parent(["code", "pre"])]
    return "\n".join(parts)


def entity_consistency(ctx: Ctx) -> list[Finding]:
    entity, page = ctx.entity, ctx.page
    if not entity or not entity.isascii() or len(_norm(entity)) < 3:
        return []
    findings = []
    letters = [re.escape(c) for c in entity if c.isalnum()]
    pattern = re.compile(r"(?<!\w)" + r"[\s\-_]?".join(letters) + r"(?!\w)", re.IGNORECASE)
    forms: dict[str, str] = {}
    for m in pattern.finditer(page.title + "\n" + _page_text(ctx)):
        forms.setdefault(m.group(0).casefold(), m.group(0))
    if len(forms) > 1:
        findings.append(Finding(
            id="aeo.entity.variants", rule=7, severity="warning", evidence=EXPERIMENTAL,
            line=line_of(ctx, page.h1) if page.h1 else None, before=" | ".join(forms.values()),
            message=(f"{entity!r} is written {len(forms)} different ways (spacing or "
                     "hyphenation). Pick one spelling and use it in the title, headings, "
                     f"schema and body. {_NO_CAUSE}")))
    if page.title and _norm(entity) not in _norm(page.title):
        findings.append(Finding(
            id="aeo.entity.title", rule=7, severity="info", evidence=EXPERIMENTAL,
            line=None, before=page.title,
            message=(f"The <title> does not name {entity!r}, the entity the H1 is about. "
                     f"Name it the same way the H1 does. {_NO_CAUSE}")))
    return findings


# --- rule 8: freshness ----------------------------------------------------------------------------------

STALE_DAYS = 730
_TIME_TAGS = ["p", "span", "div", "time", "small", "li", "em"]


_KEYWORD = re.compile(r"\b(?:updated|modified|revised)\b|হালনাগাদ|আপডেট", re.IGNORECASE)
_LEAD = re.compile(r"^[\s:\u2013\u2014-]*(?:on\s+|at\s+)?", re.IGNORECASE)


def _visible_updated(ctx: Ctx) -> tuple[date | None, Tag | None]:
    """The date that FOLLOWS an update keyword in a short, meta-like element ("Updated on
    3 March 2024", "Published 2020-01-01, updated 2024-05-01"). A sentence that merely
    mentions updating something ("We updated the pricing table on 1 Jan 2019.") has words
    between the keyword and the date, so it is not the page's date."""
    body = ctx.page.soup.find("body") or ctx.page.soup
    for el in body.find_all(_TIME_TAGS):
        text = visible_text(el)
        if not text or len(text) > 100 or len(text.split()) > 14 or not tag_visible(el):
            continue
        for match in _KEYWORD.finditer(text):
            tail = _LEAD.sub("", text[match.end():])
            found = parse_date(tail, at_start=True)
            if found is None:
                for stamp in el.find_all("time"):
                    if clean(stamp.get_text()) and clean(stamp.get_text()) in tail:
                        found = parse_date(stamp.get("datetime", ""), at_start=True)
                        break
            if found:
                return found, el
    return None, None


def _date_modified(ctx: Ctx) -> date | None:
    for node in ctx.page.jsonld:
        if isinstance(node.get("dateModified"), str) and (d := parse_date(node["dateModified"])):
            return d
    soup = ctx.page.soup
    for tag in (soup.find("meta", attrs={"property": "article:modified_time"}),
                soup.find("meta", attrs={"itemprop": "dateModified"})):
        if tag and (d := parse_date(tag.get("content", ""))):
            return d
    return None


def freshness(ctx: Ctx) -> list[Finding]:
    shown, el = _visible_updated(ctx)
    declared = _date_modified(ctx)
    line = line_of(ctx, el) if el else None
    common = {"rule": 8, "evidence": GUIDELINE}
    out = []
    if shown and declared and shown != declared:
        out.append(Finding(
            id="aeo.freshness.mismatch", severity="warning", line=line, before=el and visible_text(el),
            message=(f"The visible update date is {shown.isoformat()} but dateModified says "
                     f"{declared.isoformat()}. Make both state the date the content last "
                     "truly changed; OmniRank cannot know which is right."), **common))
    elif declared and not shown:
        out.append(Finding(
            id="aeo.freshness.not-visible", severity="info",
            message=(f"dateModified is {declared.isoformat()} but no 'Updated on' date is "
                     "visible to readers. Show the date, and only bump it when the "
                     "content really changed."), **common))
    if shown and (ctx.as_of - shown).days > STALE_DAYS:
        out.append(Finding(
            id="aeo.freshness.stale", severity="info", line=line, before=el and visible_text(el),
            rule=8, evidence=CORRELATIONAL,
            message=(f"The page says it was last updated {shown.isoformat()}, over "
                     f"{STALE_DAYS // 365} years before {ctx.as_of.isoformat()}. Review numbers, "
                     "versions and links; do not change the date unless the content changes. "
                     f"{_NO_CAUSE}")))
    return out


# --- rule 9: author and provenance ---------------------------------------------------------------------------

_ARTICLE_TYPES = {"Article", "BlogPosting", "NewsArticle", "TechArticle", "Report"}
_BYLINE_TEXT = re.compile(r"^(by|written by|author)\b|^(লেখক|লিখেছেন)", re.IGNORECASE)
_POLICY = re.compile(r"editorial|review[-_ ]policy|corrections|সম্পাদকীয়", re.IGNORECASE)


def _is_article(ctx: Ctx) -> bool:
    soup = ctx.page.soup
    kinds = {k for n in ctx.page.jsonld for k in jsonld_types(n)}
    og = soup.find("meta", attrs={"property": "og:type"})
    return bool(soup.find("article") or kinds & _ARTICLE_TYPES
                or (og and (og.get("content") or "").strip().lower() == "article"))


def _has_byline(ctx: Ctx) -> bool:
    for el in ctx.page.soup.find_all(True):
        if not tag_visible(el) or not visible_text(el):
            continue
        classes = " ".join(el.get("class") or []).lower()
        rel = [r.lower() for r in (el.get("rel") or [])]
        if "author" in rel or el.get("itemprop") == "author" or "byline" in classes \
                or re.search(r"\bauthor\b", classes):
            return True
        if el.name in ("p", "span", "div", "small", "li") and len(visible_text(el)) <= 120 \
                and _BYLINE_TEXT.match(visible_text(el)):
            return True
    return False


def author(ctx: Ctx) -> list[Finding]:
    page = ctx.page
    if not _is_article(ctx) or page.h1 is None:
        return []
    if not _has_byline(ctx):
        if acknowledged(page.h1, "aeo.author"):
            return []
        todo, edits = todo_after(ctx, page.h1, "aeo.author", (
            "add a visible byline with the real author's name and credentials, and link "
            "an editorial or review policy page. OmniRank does not name authors."))
        return [Finding(
            id="aeo.author.missing", rule=9, severity="warning", evidence=GUIDELINE,
            line=line_of(ctx, page.h1), heading=visible_text(page.h1), todo=todo, edits=edits,
            message=("No visible byline. Showing who wrote a page, and their credentials, "
                     "is advice in Google's guidance on helpful content."))]
    for link in page.soup.find_all("a"):
        if tag_visible(link) and _POLICY.search(f"{visible_text(link)} {link.get('href', '')}"):
            return []
    return [Finding(
        id="aeo.author.policy", rule=9, severity="info", evidence=GUIDELINE,
        line=line_of(ctx, page.h1), heading=visible_text(page.h1),
        message="The page has a byline but links no editorial or review policy page.")]


# --- rule 10: semantic HTML --------------------------------------------------------------------------------------

_LANDMARKS = ("main", "article", "section", "nav", "aside", "header", "footer")
_HEADING_CLASSES = {"h1", "h2", "h3", "h4", "h5", "h6", "heading"}


def semantic(ctx: Ctx) -> list[Finding]:
    soup, out = ctx.page.soup, []
    common = {"rule": 10, "evidence": GUIDELINE}
    if not soup.find("main") and not soup.find(attrs={"role": "main"}):
        out.append(Finding(id="aeo.semantic.main", severity="info", message=(
            "No <main> landmark. It marks the content a parser should read; add it by "
            f"hand, wrapping only the page's own content. {_NO_CAUSE}"), **common))
    levels = [s.level for s in ctx.page.sections]
    notes = []
    if levels.count(1) > 1:
        notes.append(f"{levels.count(1)} <h1> elements")
    for prev, nxt in itertools.pairwise(levels):
        if nxt > prev + 1:
            notes.append(f"heading level jumps from h{prev} to h{nxt}")
    if notes:
        out.append(Finding(id="aeo.semantic.headings", severity="info", message=(
            "Heading structure: " + "; ".join(notes) + f". {_NO_CAUSE}"), **common))
    for el in ctx.page.scope.find_all(["p", "div", "span"]):
        text = visible_text(el)
        if not text or not _in_content(ctx, el) or len(text.split()) > 10:
            continue
        only_bold = el.name == "p" and len([c for c in el.children if isinstance(c, Tag)]) == 1 \
            and el.find(["strong", "b"]) is not None and clean(el.get_text()) == clean(
                el.find(["strong", "b"]).get_text()) and not text.endswith((".", "।", "?", ":"))
        styled = el.name in ("div", "span") and is_plain(el) \
            and _HEADING_CLASSES & {c.lower() for c in el.get("class") or []}
        if only_bold or styled:
            out.append(Finding(id="aeo.semantic.pseudo-heading", severity="info",
                               line=line_of(ctx, el), before=text, message=(
                "This text is styled to look like a heading but is not one. Use a real "
                f"<h2>/<h3> so the section is addressable. {_NO_CAUSE}"), **common))
    if len(soup.find_all("div")) >= 15 and not soup.find(_LANDMARKS):
        out.append(Finding(id="aeo.semantic.div-soup", severity="info", message=(
            "The page is built from <div> elements with no semantic landmarks "
            f"(main, article, section, nav). {_NO_CAUSE}"), **common))
    return out


# --- rule 11: quote-ability -----------------------------------------------------------------------------------------

LONG_SENTENCE_WORDS = 40


def quotable(ctx: Ctx) -> list[Finding]:
    out = []
    soup = ctx.page.soup
    for trigger in soup.find_all(attrs={"aria-controls": True}):
        label = visible_text(trigger)
        if not tag_visible(trigger) or not is_question(label):
            continue
        for target_id in trigger["aria-controls"].split():
            target = soup.find(id=target_id)
            if target is not None and not tag_visible(target) and target.get_text(strip=True):
                out.append(Finding(
                    id="aeo.quotable.collapsed", rule=11, severity="warning",
                    evidence=EXPERIMENTAL, line=line_of(ctx, trigger), before=label,
                    message=("The answer to this question sits in a collapsed panel that "
                             "needs JavaScript to open, so it is hidden text. Use a native "
                             f"<details>/<summary> or show the answer. {_NO_CAUSE}")))
    h1 = next((s for s in ctx.page.sections if s.level == 1), None)
    if h1 and ctx.band.unit == "words":
        for para in h1.lead_paragraphs()[:1]:
            for s in sentences(visible_text(para)):
                if len(s.split()) > LONG_SENTENCE_WORDS:
                    out.append(Finding(
                        id="aeo.quotable.long-sentence", rule=11, severity="info",
                        evidence=EXPERIMENTAL, line=line_of(ctx, para), before=s,
                        message=(f"A sentence of {len(s.split())} words opens the page. Key "
                                 f"facts quote better as short standalone sentences. {_NO_CAUSE}")))
    return out


# --- rule 12: language correctness ---------------------------------------------------------------------------------------


def _script_letters(ctx: Ctx) -> dict[str, int]:
    counts = {"bengali": 0, "latin": 0}
    for node in ctx.page.scope.find_all(string=True):
        parent = node.parent
        if isinstance(node, PreformattedString) or not tag_visible(parent):
            continue
        marked = False
        for el in [parent, *parent.parents]:
            if isinstance(el, Tag) and (el.name in ("code", "pre", *NOT_CONTENT)
                                        or (el.name != "html" and el.has_attr("lang"))):
                marked = True
                break
        if marked:
            continue
        for ch in str(node):
            if not unicodedata.category(ch).startswith("L"):
                continue
            if "\u0980" <= ch <= "\u09ff":
                counts["bengali"] += 1
            elif "LATIN" in unicodedata.name(ch, ""):
                counts["latin"] += 1
    return counts


def language(ctx: Ctx) -> list[Finding]:
    counts = _script_letters(ctx)
    total = sum(counts.values())
    lang, out = ctx.page.lang, []
    common = {"rule": 12}
    bn, la = (counts["bengali"] / total, counts["latin"] / total) if total else (0.0, 0.0)
    if not lang:
        dominant = ("mostly Bengali script" if bn > 0.5 else "mostly Latin script"
                    if la > 0.5 and total >= 20 else "")
        out.append(Finding(
            id="aeo.lang.missing", severity="warning", evidence=STANDARD,
            message=("The <html> element has no lang attribute. Set it to the page's real "
                     "language" + (f" (the visible text is {dominant}, which alone does not "
                                   "identify the language)" if dominant else "") + ". OmniRank "
                     "will not choose a value."), **common))
        return out
    primary = lang.lower().split("-")[0]
    if (primary not in ("bn", "as") and bn > 0.5) \
            or (primary == "bn" and la > 0.8 and total >= 40):
        out.append(Finding(
            id="aeo.lang.mismatch", severity="warning", evidence=STANDARD, before=lang,
            message=(f'The page declares lang="{lang}" but {max(bn, la):.0%} of its visible '
                     f"letters are {'Bengali' if bn > la else 'Latin'} script."), **common))
    elif total >= 20 and bn >= 0.15 and la >= 0.15:
        out.append(Finding(
            id="aeo.lang.mixed", severity="info", evidence=GUIDELINE,
            message=(f"Bengali ({bn:.0%}) and Latin-script ({la:.0%}) text are mixed with no "
                     'lang attribute on the inline parts. Wrap the minority-language '
                     'phrases in <span lang="..."> and spell transliterated terms one '
                     "way throughout."), **common))
    return out


_OPEN_TODO = re.compile(r"<!--\s*OMNIRANK-TODO:(.*?)-->", re.DOTALL)


def open_todos(ctx: Ctx) -> list[Finding]:
    """Housekeeping, not one of the twelve rules: a TODO block is a placeholder the author
    still owes. It is reported on every run until it is replaced or deleted."""
    return [Finding(
        id="aeo.todo.open", rule=0, severity="info", evidence=GUIDELINE,
        line=ctx.src.line_at(m.start()), before=clean(m.group(1)),
        message=("An OMNIRANK-TODO block is still open. Write the missing content from facts "
                 "you can source, then delete the block; do not publish the comment."))
        for m in _OPEN_TODO.finditer(ctx.src.text)]


RULES = (bluf, question_headings, passage, facts, lists_tables, definition,
         entity_consistency, freshness, author, semantic, quotable, language, open_todos)
