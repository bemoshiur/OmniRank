# Launch checklist (manual, off-repo)

Nothing on this page has been done. Every item is a manual task for a person, starts
unchecked and is marked **NOT DONE**. When you do one, change `[ ]` to `[x]`, replace
`NOT DONE` with the date and the link to the evidence (the post, the listing, the merged
pull request), and commit that change. A box without a link is not done.

This is the off-repo half of section 14 of the project plan. Visibility off the repository
comes from real mentions by real people; the plan's evidence tag for that is
`[correlational]`, so nothing here promises a ranking, a citation or a number of stars.

## Ground rules

- **No fake engagement.** No fake stars, no purchased engagement, no sock-puppet accounts or
  answers, no asking friends to upvote on a schedule, no spam submissions. They break
  platform rules and destroy trust.
- **No pre-written post copy lives in this repository.** Write each post yourself, for that
  place, in your own words. Say what OmniRank is, what it cannot do (see
  [evidence and limits](site/evidence-and-limits.html)) and that it is unreleased where it
  is. Do not paste the same text into several places.
- **Read the current rules of each place yourself, on the day.** This page does not restate
  them because they change. Where a rules page was opened and exists, it is linked; where it
  was not opened, none is linked.
- Disclose that you are the author. Answer questions honestly, including "it does not do
  that yet".
- Do not post to a community you have not read first. Skip any place whose rules do not
  allow your post.
- Respond to every issue and pull request within 48 hours for the first 90 days
  (project plan section 14).

## 0. Preconditions

- [ ] NOT DONE: The repository is public with the description (350 characters or fewer) and
  topics from section 14 of the plan set by the owner.
- [ ] NOT DONE: GitHub Pages is enabled for the repository and
  <https://bemoshiur.github.io/OmniRank/> loads. **UNVERIFIED**: nobody has confirmed this.
  Re-run `omnirank sweep https://bemoshiur.github.io/OmniRank/` against the live site and
  record the result; the local score in the tests does not observe live headers.
- [ ] NOT DONE: A tagged release (the plan names `v1.0.0`) with human-readable notes, and the
  skill archive attached if the release workflow produces one.
- [ ] NOT DONE: The README, the demo recording and the social preview image match the
  released behaviour. The README still says "not published to PyPI".
- [ ] NOT DONE: GitHub Discussions is enabled and a few real questions and answers are seeded
  (plan section 14, item 7).
- [ ] NOT DONE: Issues labelled `good first issue` and `help wanted` exist and are real.

## 1. Listings

Verify that each list or registry exists, is maintained and accepts your kind of project
before you submit. Open a pull request only where the list's own rules allow it.

- [ ] NOT DONE: PyPI release. The package is not published today. Guide:
  <https://packaging.python.org/en/latest/tutorials/packaging-projects/>. Update the README
  install section only after the release exists.
- [ ] NOT DONE: npm wrapper (`npx omnirank`) that shells to the Python engine. Not built.
- [ ] NOT DONE: GitHub Marketplace listing for the Action. The action is not listed today.
  Guide:
  <https://docs.github.com/en/actions/sharing-automations/creating-actions/publishing-actions-in-github-marketplace>.
- [ ] NOT DONE: MCP registries and directories. Find which ones currently exist and are
  maintained, read each submission rule, then submit. The MCP server has not been tried with
  a real MCP client; say so.
- [ ] NOT DONE: Agent-skill directories, found and checked for maintenance first.
- [ ] NOT DONE: An awesome list for Claude Code or agent skills, if one exists, is maintained
  and its rules allow the submission.
- [ ] NOT DONE: An awesome list for SEO tools, same conditions.
- [ ] NOT DONE: An awesome list for MCP servers, same conditions.

## 2. Consistent entity profile

- [ ] NOT DONE: The same name, one-line description and links on GitHub, PyPI (once
  released), LinkedIn, the personal site and the company pages.
- [ ] NOT DONE: `sameAs` links in `docs/site/site.config.json` list those profiles. The file
  currently lists only the GitHub repository; add a profile only once it exists, then run
  `python scripts/build-site.py`.

## 3. Launch posts

One post per place, written fresh, after the preconditions are done. Read the rules first.

- [ ] NOT DONE: Show HN. Rules: <https://news.ycombinator.com/showhn.html>. The project must
  be something people can try, and you must be around to answer.
- [ ] NOT DONE: Reddit, in each community that allows it, after reading its sidebar rules:
  r/SEO, r/ClaudeAI, r/opensource, r/webdev. Many communities restrict self-promotion; one
  refusal is a reason to skip that community, not to rephrase.
- [ ] NOT DONE: Product Hunt. Launch guide (redirect target of the site's launch page, not
  opened by the author of this checklist):
  <https://help.producthunt.com/en/collections/19793093-launch-guide>.
- [ ] NOT DONE: dev.to article (read its rules first).
- [ ] NOT DONE: Hashnode article.
- [ ] NOT DONE: Medium article.
- [ ] NOT DONE: LinkedIn post in English.
- [ ] NOT DONE: LinkedIn post in Bengali, written by a fluent writer, not machine-translated
  without review.
- [ ] NOT DONE: X post or thread.
- [ ] NOT DONE: YouTube demo video (real terminal output, nothing staged).
- [ ] NOT DONE: Bangladesh developer communities, each after reading its rules.

## 4. Original data post

- [ ] NOT DONE: A post of real findings from opt-in sweeps ("the most common schema
  mistakes"), published only with the method and the dataset. The State of GEO method is in
  [state-of-geo/methodology.md](state-of-geo/methodology.md); **the dataset is not yet
  collected**, so there is nothing to post yet.

## 5. The 48-hour coordinated launch

Do not start until sections 0 to 2 are done. Times are relative to the first post.

- [ ] NOT DONE: Hour 0 to 2: publish the release notes and the first post; keep the issue
  tracker and the post open and answer every comment honestly.
- [ ] NOT DONE: Hour 2 to 24: post to the other places one at a time, each written for it,
  not all at once, and not the same text.
- [ ] NOT DONE: Hour 24 to 48: reply to every issue, discussion and comment; write down what
  people could not do, and turn real failures into issues.
- [ ] NOT DONE: After hour 48: record where posts went live and what happened, with links, in
  the issue tracker. Do not record numbers you did not observe.

## 6. After the launch

- [ ] NOT DONE: Re-sweep the live site and fix any finding that is a genuine site issue.
- [ ] NOT DONE: Re-check every competitor price and statement on the comparison page and
  update the "checked on" dates before the page is promoted anywhere.
