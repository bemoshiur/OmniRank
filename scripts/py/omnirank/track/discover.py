"""Prompt discovery for `omnirank track discover`: the owner's own Search Console queries
become a prompt set file in the format `omnirank track ai --prompts` reads.

Pure logic, no I/O, no network, no LLM. Prompt text is the owner's query text plus the fixed
strings in ``discover_constants.TEMPLATES`` (the only wording OmniRank adds is a trailing
"?" on a how-to prompt); nothing is paraphrased or invented.

Steps (all deterministic):

1. Queries are merged by normalized text (NFKC, casefold, whitespace); clicks and
   impressions are summed and the displayed variant is the one with the most impressions
   (ties: the smallest string).
2. Unsafe queries are dropped and counted by reason: ``unsafe`` (control, bidi or other
   invisible format characters; zero-width joiners are kept only in Indic text; longer than
   ``MAX_QUERY_CHARS``; no letter), ``injection_like`` (instruction-like phrases, template
   markers) and ``pii_like`` (``@``, ``://``, "at ... dot com", 7+ digits in one run with
   separators, IBAN-like, long secret-like tokens). Best-effort [heuristic] filters; queries
   come from strangers and the owner must review the file (``DC.FILTER_NOTE``).
3. Queries below ``--min-impressions`` are dropped when the export has impressions.
4. Each remaining query gets ONE category, by cue, in this order of precedence:
   comparison, branded, local, how-to (a question); so "why is acme slow" is branded. A query with no cue is skipped and
   counted, never guessed.
5. Within a category, rank = impressions desc, clicks desc, normalized query asc; a prompt
   whose text equals a higher-ranked one (ignoring case, spacing and trailing "?") is a
   duplicate and dropped.
6. Caps: ``per_category`` first, then ``max_prompts`` taken round-robin by rank across the
   categories, so one busy category cannot crowd the others out.
"""
from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from ..packs.gsc import norm_query
from . import analysis
from . import discover_constants as DC
from .ai_prompts import MAX_PROMPTS, BrandSpec, Prompt


class DiscoverError(Exception):
    pass


@dataclass(frozen=True)
class QueryStat:
    query: str
    clicks: int
    impressions: int | None


@dataclass
class Selection:
    prompts: list[Prompt]
    sources: dict[str, QueryStat]
    skipped: dict[str, int]
    candidates: dict[str, int] = field(default_factory=dict)


def tokens(text: str) -> list[str]:
    """Words of the NFKC-casefolded text: runs of letters, marks and numbers (Bengali vowel
    signs are marks, which Python's ``\\w`` does not cover) and zero-width joiners inside a
    word; everything else separates."""
    out: list[str] = []
    cur: list[str] = []
    for ch in unicodedata.normalize("NFKC", text).casefold():
        cat = unicodedata.category(ch)
        if cat[0] in "LMN" or (ch in "‌‍" and cur):
            cur.append(ch)
        elif cur:
            out.append("".join(cur))
            cur = []
    if cur:
        out.append("".join(cur))
    return out


def _clean(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).split())


_INJECTION = [re.compile(p) for p in DC.INJECTION_PATTERNS]
_PII = [re.compile(p) for p in DC.PII_PATTERNS]
_DIGITS = re.compile(DC.DIGIT_RUN_PATTERN)
_SECRET = re.compile(rf"[A-Za-z0-9+/_=-]{{{DC.SECRET_TOKEN_MIN},}}")


def _indic(text: str) -> bool:
    return any(0x0900 <= ord(c) <= 0x0DFF for c in text)


def _reject(raw: str) -> str | None:
    """Why a raw query must not become a prompt: ``unsafe`` (control, invisible or bidi
    characters, too long, no letter), ``injection_like`` or ``pii_like``; else None."""
    if analysis._CTRL.search(raw):
        return "unsafe"
    text = _clean(raw)
    if not text or len(text) > DC.MAX_QUERY_CHARS:
        return "unsafe"
    indic = _indic(text)
    for ch in text:
        if unicodedata.category(ch) == "Cf" and not (ch in "\u200c\u200d" and indic):
            return "unsafe"
    if not any(unicodedata.category(c)[0] == "L" for c in text):
        return "unsafe"
    low = unicodedata.normalize("NFKC", text).casefold()
    if any(p.search(low) for p in _INJECTION):
        return "injection_like"
    if any(p.search(low) for p in _PII):
        return "pii_like"
    if any(sum(c.isdigit() for c in m.group()) > DC.MAX_DIGITS_IN_RUN
           for m in _DIGITS.finditer(text)):
        return "pii_like"
    for tok in _SECRET.findall(text):
        if any(c.isdigit() for c in tok) or (tok != tok.lower() and tok != tok.upper()):
            return "pii_like"
    return None


def aggregate(stats: Iterable[QueryStat]) -> list[QueryStat]:
    groups: dict[str, list[QueryStat]] = {}
    for s in stats:
        groups.setdefault(norm_query(s.query), []).append(s)
    out = []
    for key in sorted(groups):
        rows = groups[key]
        shown = min(rows, key=lambda r: (-(r.impressions or 0), _clean(r.query)))
        imps = [r.impressions for r in rows if r.impressions is not None]
        out.append(QueryStat(_clean(shown.query), sum(r.clicks for r in rows),
                             sum(imps) if imps else None))
    return out


def _has_phrase(toks: Sequence[str], phrase: Sequence[str]) -> bool:
    n = len(phrase)
    return any(tuple(toks[i:i + n]) == tuple(phrase) for i in range(len(toks) - n + 1))


def local_term_tokens(terms: Iterable[str]) -> tuple[tuple[str, ...], ...]:
    out = []
    for t in terms:
        toks = tokens(t)
        if not toks or len("".join(toks)) < DC.MIN_LOCAL_TERM_CHARS:
            raise DiscoverError(f"a --local-term needs at least {DC.MIN_LOCAL_TERM_CHARS} "
                                "letters or digits (short terms match too much)")
        out.append(tuple(toks))
    if len(out) > DC.MAX_LOCAL_TERMS:
        raise DiscoverError(f"at most {DC.MAX_LOCAL_TERMS} --local-term values")
    return tuple(out)


def classify(query: str, brand: BrandSpec | None,
             local_terms: Iterable[str | tuple[str, ...]] = ()) -> str | None:
    """comparison > branded > local > how-to (a question) > None."""
    toks = tokens(query)
    if not toks:
        return None
    if any(t in DC.COMPARISON_TOKENS for t in toks) or any(
            _has_phrase(toks, p) for p in DC.COMPARISON_PHRASES):
        return "comparison"
    if brand is not None and analysis.find_first(
            query, [*brand.names, *brand.domains]) is not None:
        return "branded"
    extra = [tuple(tokens(t)) if isinstance(t, str) else t for t in local_terms]
    if any(_has_phrase(toks, p) for p in (*DC.LOCAL_PHRASES, *extra) if p):
        return "local"
    if (_clean(query).endswith(DC.QUESTION_MARKS) or toks[0] in DC.QUESTION_WORDS_EN
            or any(t in DC.QUESTION_WORDS_BN for t in toks)):
        return "how-to"
    return None


def render(category: str, query: str) -> str:
    """The prompt text: the query through its fixed template (TEMPLATE TEXT)."""
    if category == "how-to" and query.endswith(DC.QUESTION_MARKS):
        return query
    return DC.TEMPLATES[category].replace("{query}", query)


def _dedupe_key(text: str) -> str:
    key = norm_query(text)
    while key.endswith(DC.QUESTION_MARKS):
        key = key[:-1].rstrip()
    return key


def _rank(s: QueryStat) -> tuple:
    return (-(s.impressions or 0), -s.clicks, norm_query(s.query))


def select(stats: Iterable[QueryStat], brand: BrandSpec | None, *,
           per_category: int = DC.DEFAULT_PER_CATEGORY, max_prompts: int = DC.DEFAULT_MAX_PROMPTS,
           min_impressions: int = DC.DEFAULT_MIN_IMPRESSIONS,
           local_terms: Iterable[str | tuple[str, ...]] = ()) -> Selection:
    if not 1 <= per_category <= MAX_PROMPTS:
        raise DiscoverError(f"--per-category must be 1..{MAX_PROMPTS}")
    if not 1 <= max_prompts <= MAX_PROMPTS:
        raise DiscoverError(f"--max-prompts must be 1..{MAX_PROMPTS}")
    if isinstance(min_impressions, bool) or min_impressions < 0:
        raise DiscoverError("--min-impressions must be 0 or more")
    local_terms = tuple(local_terms)
    skipped: Counter[str] = Counter()
    safe: list[QueryStat] = []
    dropped: dict[str, set[str]] = {}
    for s in stats:
        why = _reject(s.query)
        if why:
            dropped.setdefault(why, set()).add(norm_query(s.query))
        else:
            safe.append(s)
    merged = aggregate(safe)
    kept = {norm_query(s.query) for s in merged}
    for why, keys in dropped.items():
        skipped[why] = len(keys - kept)
    ranked = sorted(merged, key=_rank)
    cands: dict[str, list[tuple[QueryStat, str]]] = {c: [] for c in DC.CATEGORY_ORDER}
    seen: set[str] = set()
    for s in ranked:
        if s.impressions is not None and s.impressions < min_impressions:
            skipped["low_impressions"] += 1
            continue
        cat = classify(s.query, brand, local_terms)
        if cat is None:
            skipped["unclassified"] += 1
            continue
        text = render(cat, s.query)
        key = _dedupe_key(text)
        if key in seen:
            skipped["duplicate"] += 1
            continue
        seen.add(key)
        cands[cat].append((s, text))
    counts = {c: len(v) for c, v in cands.items()}
    capped = {c: v[:per_category] for c, v in cands.items()}
    chosen: dict[str, list[tuple[QueryStat, str]]] = {c: [] for c in DC.CATEGORY_ORDER}
    total, rank = 0, 0
    while total < max_prompts and any(len(v) > rank for v in capped.values()):
        for c in DC.CATEGORY_ORDER:
            if total < max_prompts and len(capped[c]) > rank:
                chosen[c].append(capped[c][rank])
                total += 1
        rank += 1
    prompts: list[Prompt] = []
    sources: dict[str, QueryStat] = {}
    for c in DC.CATEGORY_ORDER:
        for n, (s, text) in enumerate(chosen[c], start=1):
            pid = f"{c}-{n}"
            prompts.append(Prompt(pid, c, unicodedata.normalize("NFC", text)))
            sources[pid] = s
    return Selection(prompts, sources, {k: v for k, v in skipped.items() if v}, counts)


def prompt_file(prompts: Sequence[Prompt]) -> dict:
    return {"version": 1, "prompts": [{"id": p.id, "category": p.category, "text": p.text}
                                      for p in prompts]}


def stats_from_table(table) -> list[QueryStat]:
    """From ``packs.gsc.load_export`` (the loader the blog pack uses)."""
    if "query" not in table.columns:
        raise DiscoverError("the CSV needs a 'Query' column (Search Console > Performance > "
                            "Queries > Export); columns found: "
                            + (", ".join(table.columns.values()) or "none"))
    return [QueryStat(r.query, r.clicks, r.impressions) for r in table.rows
            if r.query is not None]


def stats_from_gsc_rows(rows: Iterable) -> list[QueryStat]:
    """From ``connect.gsc.GscClient.query(..., ["query"])`` rows."""
    out = []
    for r in rows:
        q = r.dims.get("query")
        if isinstance(q, str):
            out.append(QueryStat(q, round(r.clicks), round(r.impressions)))
    return out
