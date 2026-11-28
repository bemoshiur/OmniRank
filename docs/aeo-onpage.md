# `omnirank aeo`: on-page answer-engine checks

```bash
omnirank aeo https://example.com/guide --root .     # locate the source file, then check it
omnirank aeo --file public/guide.html --json        # check a local HTML file
```

Unreleased. `omnirank aeo` reads one page, extracts its target question(s), primary
entity and intent, evaluates the twelve on-page rules from the plan (section 7), and
prints each finding with `file:line`, the text before and after, an evidence tag, and one
unified diff for the edits it can make safely. **It writes nothing.** Applying the diff
through `omnirank apply` (the `drafted` fix tier) is not built: take the diff by hand
(`git apply`) or ignore it.

Exit codes: `0` no findings, `1` findings reported, `2` usage error, unreadable input or a
page that could not be fetched.

## The hard rule: no invented copy

Every sentence, heading or word the tool puts on a page is text **already on that page**,
moved, trimmed or restated. It never writes a new sentence, a number, a date, a name or a
source. When a rule needs a fact the page does not contain, it inserts a marked block
instead and leaves the writing to you:

```html
<!-- OMNIRANK-TODO: [aeo.facts] cite a source and the date or period for the figure in "Sales grew by 40% after the change.", or remove the figure. OmniRank does not add or estimate statistics. -->
```

A TODO is acknowledged: running the tool again does not repeat it, and a page whose
findings are all addressed (or acknowledged) yields no findings.

The test suite enforces this with a real check, not a promise: it tokenises the source
page's visible text, then asserts every content word in every added or changed line of a
diff appears in that token set. Function words are exempt; the list is
`STOPWORDS` in `tests/_aeo_support.py` (English articles, prepositions, auxiliaries and a
few Bengali postpositions and copulas), kept short on purpose. Bengali tokens are compared
as-is. The checker itself is tested against an invented sentence.

## What is read as page text

Only text a visitor can see. Text inside `hidden`, `aria-hidden="true"`, `sr-only`,
`visually-hidden`, `display:none`, `visibility:hidden`, `<script>`, `<style>`,
`<template>` and `<noscript>`, and the page chrome (`<nav>`, `<footer>`, `<aside>`,
`<form>`), is never counted as an answer, a claim or a heading.

## The rules

Each finding carries an evidence tag from plan section 2. `[correlational]` findings say
so in their text: observational studies only, and OmniRank does not claim the change
causes citations or rankings. Nothing here promises a rank or a citation.

| # | Rule | Finding ids | Tag | What it does |
|---|---|---|---|---|
| 1 | BLUF: 40-60 words under the H1 and under each question H2/H3 | `aeo.bluf.length`, `aeo.bluf.buried` | correlational | Keeps the first whole sentences that fit the band and leaves the rest of the paragraph right after; or, for an entity page whose definition sentence is buried, moves that sentence (and the sentences after it) directly under the H1. If the page has too little text it adds a TODO. 80-200 characters for scripts with no word separator (CJK), chosen from `<html lang>`. Bylines and date lines under the H1 are skipped, not mistaken for the answer |
| 2 | Question-shaped H2/H3, never all | `aeo.question-heading.convert`, `aeo.question-heading.all` | correlational | Turns a heading into the question its own first sentence already asks (the sentence moves up into the heading). At least a third of the H2/H3 stay statements; a page where every heading is already a question gets advice, not a diff |
| 3 | Passage self-sufficiency | `aeo.passage.pronoun` | correlational | A paragraph opening with a bare "It"/"This" plus a verb gets the page's own entity name. Other pronoun openings (including Bengali) are flagged without a diff |
| 4 | Facts with units, dates and sources | `aeo.facts.unsourced` | guideline | A percentage, currency or "million" figure with no link, citation or "according to" in its paragraph gets a TODO. The tool never supplies a source or a figure |
| 5 | Real lists and tables | `aeo.list.markup`, `aeo.table.header`, `aeo.table.image`, `aeo.table.missing` | guideline, `[standard]` for headers | Three or more consecutive `<p>` typed "1. 2. 3." or "- - -" become `<ol>`/`<ul>` (markers dropped, words unchanged); a header-less table whose first row is short labels gets `<th scope="col">`; a table delivered as an image, or a comparison page with no table, is flagged |
| 6 | Definition sentence | `aeo.definition.missing`, `aeo.definition.later` | correlational | An entity page ("What is X?") with no "X is ..." sentence gets a TODO under the H1; a definition that sits lower is reported |
| 7 | Entity consistency | `aeo.entity.variants`, `aeo.entity.title` | correlational | The entity written several ways (spacing/hyphenation; case alone is ignored), or a `<title>` that never names it. Advice only |
| 8 | Freshness | `aeo.freshness.mismatch`, `.not-visible`, `.stale` | guideline | Visible "Updated on" vs `dateModified`; a `dateModified` readers cannot see; a page last updated over two years before the run date. It never edits a date |
| 9 | Author and provenance | `aeo.author.missing`, `aeo.author.policy` | guideline | On article-like pages: no visible byline gets a TODO (no name is invented); a byline with no editorial/review-policy link is advice |
| 10 | Semantic HTML | `aeo.semantic.main`, `.headings`, `.pseudo-heading`, `.div-soup` | correlational | No `<main>`, several `<h1>`, skipped heading levels, bold paragraphs or `class="h2"` divs standing in for headings. Advice only |
| 11 | Quote-ability | `aeo.quotable.collapsed`, `aeo.quotable.long-sentence` | correlational | A question whose answer sits in a collapsed, JavaScript-toggled panel; an opening sentence over 40 words. `<details>` is fine |
| 12 | Language correctness | `aeo.lang.missing`, `.mismatch`, `.mixed` | standard / guideline | Missing `<html lang>` (no value is guessed: Bengali script alone does not distinguish Bengali from Assamese); `lang` that contradicts the script; mixed Bengali and English text with no `lang` on the inline part. Transliteration consistency is not checked |

Target questions are the H1-H3 headings that are questions (a trailing `?`, or an
English wh-/auxiliary opening). Intent is one of define / compare / how-to / list / local /
transactional, read from the H1 and `<title>`; when nothing says, it is `unknown`, never a
default. The primary entity comes from a "What is X?" / "X কী?" heading, or a JSON-LD
`Product`, `SoftwareApplication`, `Organization` or `Service` name.

## What it refuses to edit

- A paragraph containing a link, emphasis or any inline markup (rewriting the text would
  drop the markup): the finding is reported with no diff.
- A page whose parsed structure and source bytes disagree (an unclosed `<p>`, a script or
  comment inside the element): the finding is reported with no diff.
- A proposal that overlaps another one in the same diff: the later one is kept as advice;
  apply the diff and run again.
- Pages with `noindex`, and pages with no `<h1>` or no text: skipped, not scored.

Rewrites join sentences with single spaces, so whitespace inside a rewritten paragraph is
normalised; entities such as `&amp;` are re-escaped.

## Where findings point

`--file PATH` reports `PATH:line`. With a URL and `--root`, the locator resolves the URL to
a source file; when it finds a plain `.html` file with `exact` or `inferred` confidence, that
file is read (the URL is not fetched) and findings and diff refer to it. Otherwise the
fetched page is checked, findings carry the URL, and no diff is produced: the located
file is a template or framework source this command does not edit. The diff is a standard
unified diff (`git apply` and `omnirank apply`'s strict patch parser both accept it).

## Limits

- Heuristics, not understanding. Intent, entity and question detection are pattern based
  and English/Bengali oriented; other languages mostly get the structural rules.
- 40-60 words is the plan's band, not a measured threshold. The existing `aeo.answerBlock`
  config is read by `omnirank sweep`, not by this command.
- Only static HTML is read. Content rendered by JavaScript is not seen, so a page that
  assembles its answer client-side may be reported as having none.
- Tables and lists are only restructured when the markup is simple (bare `<p>` runs, a
  header-less table with label-only first row).
