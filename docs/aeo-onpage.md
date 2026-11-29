# `omnirank aeo`: on-page answer-engine checks

```bash
omnirank aeo https://example.com/guide --root .     # locate the source file, then check it
omnirank aeo --file public/guide.html --json        # check a local HTML file
```

New in v0.5.0. `omnirank aeo` reads one page, extracts its target question(s), primary
entity and intent, evaluates the twelve on-page rules from the plan (section 7), and
prints each finding with `file:line`, the text before and after, an evidence tag, and one
unified diff for the edits it can make safely. **It writes nothing.** Applying the diff
through `omnirank apply` (the `drafted` fix tier) is not built: take the diff by hand
(`git apply`) or ignore it.

Testing aid: `OMNIRANK_AS_OF=YYYY-MM-DD` pins the date used by the stale-content rule (and
by `pack blog`'s future-date check) so fixtures do not rot; unset, the system date is used and
a malformed value exits 2. The test suite pins it to 2026-11-29.

Exit codes: `0` no findings (an open `OMNIRANK-TODO` block counts as a finding, see below), `1` findings reported, `2` usage error, unreadable input or a
page that could not be fetched.

## The hard rule: no invented copy

Every sentence, heading or word the tool puts on a page is text **already on that page**,
moved, trimmed or restated. It never writes a new sentence, a number, a date, a name or a
source. When a rule needs a fact the page does not contain, it inserts a marked block
instead and leaves the writing to you:

```html
<!-- OMNIRANK-TODO: [aeo.facts] cite a source and the date or period for the figure in "Sales grew by 40% after the change.", or remove the figure. OmniRank does not add or estimate statistics. -->
```

Running the tool again does not repeat the rule's own finding for a block it already
left, but it reports the open block itself (`aeo.todo.open`) until you resolve it.

The test suite enforces this with a real check, not a promise: it tokenises the source
page's visible text, then asserts every content word in every added or changed line of a
diff appears in that token set (symbols such as `%` and `$` are kept, so a changed figure
fails), and that every added text block is a contiguous run of the page's own text, in order
(list markers aside), so a reordered or spliced answer fails even though every word is
present. That check uses no sentence splitter. Function words are exempt; the list is
`STOPWORDS` in `tests/_aeo_support.py` (English articles, prepositions, auxiliaries and a
few Bengali postpositions and copulas), kept short on purpose. Bengali tokens are compared
as-is. The checker itself is tested against an invented sentence.

## What is read as page text

Only text a visitor can see. Text inside `hidden`, `aria-hidden="true"`, `sr-only`,
`visually-hidden`, `display:none`, `visibility:hidden`, `<script>`, `<style>`,
`<template>` and `<noscript>`, and the page chrome (`<nav>`, `<footer>`, `<aside>`,
`<form>`), is never counted as an answer, a claim or a heading.

## The rules

Each finding carries an evidence tag from plan section 2. Rules for which no study is
cited here (1, 2, 3, 6, 7, 11) are `[experimental]`; only the stale-date finding is
`[correlational]`; sources, authorship, lists, semantic HTML, date mismatches and mixed language
are `[guideline]` (advice in HTML or search-engine guidance, not a measured effect); header
cells and `lang` are `[standard]`. Findings tagged correlational or experimental say that
the tag is the limit of the evidence and that OmniRank does not claim the change causes
citations or rankings. Nothing here promises a rank or a citation.

| # | Rule | Finding ids | Tag | What it does |
|---|---|---|---|---|
| 1 | BLUF: 40-60 words under the H1 and under each question H2/H3 | `aeo.bluf.length`, `aeo.bluf.buried` | experimental | The answer is only ever a **prefix of the existing sentences, in their original order**; nothing is reordered. It keeps the first whole sentences that fit the band and leaves the rest of the paragraph right after. It refuses (advice plus a TODO, no text change) when the first or last kept sentence starts with a dependent word (However, But, Also, It, This, These, They, That, Such, Then, Moreover; Bengali এটি, এগুলো, তারা, তবে, কিন্তু), when a kept sentence points elsewhere (above, below, previous, following, mentioned, this section), when the sentence left behind starts with such a word, or when a sentence left behind carries a scope or qualifier (only, legacy, deprecated, discontinued, note, applies to, does not apply, except, unless, as of, version markers, "this page/section/article"). An entity page whose definition sentence is not first gets a TODO (`aeo.bluf.buried`), not a move. If the page has too little text it adds a TODO. 80-200 characters for scripts with no word separator (CJK), chosen from `<html lang>`. Bylines and date lines under the H1 are skipped, not mistaken for the answer. Sentence splitting does not split after common abbreviations (approx., Ltd., Dr., no., etc.) or before a digit or lowercase letter |
| 2 | Question-shaped H2/H3, never all | `aeo.question-heading.convert`, `aeo.question-heading.all` | experimental | Turns a heading into the question its own first sentence already asks (the sentence moves up into the heading), only when that question contains every content word of the old heading and is neither a call to action ("Want to learn more?") nor a second-person hook ("Are you tired of ...?"). At least a third of the H2/H3 stay statements; a page where every heading is already a question gets advice, not a diff |
| 3 | Passage self-sufficiency | `aeo.passage.pronoun` | experimental | A paragraph opening with a bare pronoun ("It", "This", "They", Bengali "এটি"...) is reported with a TODO block. **Flag only**: the tool never substitutes a name, because what the pronoun refers to is not reliably on the page (the H1's entity is often not the referent) |
| 4 | Facts with units, dates and sources | `aeo.facts.unsourced` | guideline | A percentage, currency or "million" figure with no link, citation or "according to" in its paragraph gets a TODO. The tool never supplies a source or a figure |
| 5 | Real lists and tables | `aeo.list.markup`, `aeo.table.header`, `aeo.table.image`, `aeo.table.missing` | guideline, `[standard]` for headers | Three or more consecutive `<p>` typed "1. 2. 3." or "- - -" become `<ol>`/`<ul>` (markers dropped, words unchanged); a header-less table whose first row is short labels gets `<th scope="col">`; a table delivered as an image, or a comparison page with no table, is flagged |
| 6 | Definition sentence | `aeo.definition.missing`, `aeo.definition.later` | experimental | An entity page ("What is X?") with no "X is ..." sentence gets a TODO under the H1; a definition that sits lower is reported |
| 7 | Entity consistency | `aeo.entity.variants`, `aeo.entity.title` | experimental | The entity written several ways (spacing/hyphenation; case alone is ignored), or a `<title>` that never names it. Advice only |
| 8 | Freshness | `aeo.freshness.mismatch`, `.not-visible`, `.stale` | guideline (`.stale` is correlational) | Visible "Updated on" vs `dateModified`; a `dateModified` readers cannot see; a page last updated over two years before the run date (tagged `[correlational]`, the other two `[guideline]`). The date read is the one that directly follows an update keyword in a short meta-like element or its `<time datetime>`; a body sentence such as "We updated the pricing table on 1 Jan 2019" is not the page date. It never edits a date |
| 9 | Author and provenance | `aeo.author.missing`, `aeo.author.policy` | guideline | On article-like pages: no visible byline gets a TODO (no name is invented); a byline with no editorial/review-policy link is advice |
| 10 | Semantic HTML | `aeo.semantic.main`, `.headings`, `.pseudo-heading`, `.div-soup` | guideline | No `<main>`, several `<h1>`, skipped heading levels, bold paragraphs or `class="h2"` divs standing in for headings. Advice only |
| 11 | Quote-ability | `aeo.quotable.collapsed`, `aeo.quotable.long-sentence` | experimental | A question whose answer sits in a collapsed, JavaScript-toggled panel; an opening sentence over 40 words. `<details>` is fine |
| 12 | Language correctness | `aeo.lang.missing`, `.mismatch`, `.mixed` | standard / guideline | Missing `<html lang>` (no value is guessed: Bengali script alone does not distinguish Bengali from Assamese); `lang` that contradicts the script; mixed Bengali and English text with no `lang` on the inline part. Transliteration consistency is not checked |

Target questions are the H1-H3 headings that are questions (a trailing `?`, or an
English wh-/auxiliary opening). Intent is one of define / compare / how-to / list / local /
transactional, read from the H1 and `<title>`; when nothing says, it is `unknown`, never a
default. The primary entity comes from a "What is X?" / "X কী?" heading, or a JSON-LD
`Product`, `SoftwareApplication` or `Service` name that the H1 shows verbatim. An
`Organization` or publisher name is never used, and a name found only in markup is not
the entity.

Open `OMNIRANK-TODO` blocks are reported on every run (`aeo.todo.open`, info, with its
line) until you write the content and delete the block; they are never silently accepted.
Inserted lines use the file's own line ending (LF or CRLF).

Because an open TODO is a finding, the exit code stays `1` until every TODO block has been
resolved (the content written and the comment deleted). `--json` consumers can separate
them: `aeo.todo.open` has severity `info` (rule `0`), so filtering on severity `warning`
or on the `id` leaves only the content findings.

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
