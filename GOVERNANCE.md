# Governance

OmniRank is a small, single-maintainer open-source project. This page says how decisions
are made so contributors know what to expect. It describes how the project works today; it
does not describe committees, funding or a contributor base that do not exist.

## Maintainer

OmniRank is maintained by S M Moshiur Rahman, TICON System Limited
(<https://ticonsys.com>). The maintainer owns the repository, reviews every change (see
[`.github/CODEOWNERS`](.github/CODEOWNERS)), and cuts releases.

## How decisions are made

- The maintainer decides. There is no voting body.
- Every change, including the maintainer's own, goes through a pull request. Follow
  [CONTRIBUTING.md](.github/CONTRIBUTING.md) and the pull request template.
- Disagreement is welcome in the pull request or issue. Give the reasoning and the
  evidence; the maintainer makes the final call and states why.
- Behaviour that users can see (command names, exit codes, output) changes only with a
  [CHANGELOG](CHANGELOG.md) entry. Deprecations keep the old name working for at least one
  release.

## Evidence rule

No unsourced claims. Anything the tool, the docs or the README states about search or AI
engines must either be backed by a public standard or official documentation, or be
labelled with the evidence tag that says how weak the evidence is (see
[ROADMAP.md](ROADMAP.md#evidence-tags)). Numbers, scores, download counts, stars, pages and
links must be real and reproducible; invented data is rejected in review. Output the tool
did not produce is not quoted as if it did.

## How to become a maintainer

There is no fixed ladder. The route is:

1. Land several merged pull requests that follow the evidence rule and the test-first
   workflow in CONTRIBUTING.md.
2. Review other people's pull requests constructively.
3. Ask the maintainer, by email (below) or in an issue, to be added.

Adding a maintainer is the current maintainer's decision, and repository access is granted
by the maintainer. This page will be updated if that ever changes.

## Contact

Governance questions and anything private: **moshiur@ticonsys.com** (the same address as
[SECURITY.md](.github/SECURITY.md)). Security problems go through the process in
SECURITY.md, not through public issues. General help is described in
[SUPPORT.md](.github/SUPPORT.md).
