# Releasing OmniRank

This is the manual checklist for publishing a release. **For 0.5.0, every step below is
NOT DONE.** The repository is prepared (version bumped, CHANGELOG dated, release notes in
[RELEASE_NOTES_0.5.0.md](RELEASE_NOTES_0.5.0.md), artifacts built locally once), but
nothing has been tagged, pushed, uploaded or announced. Each step needs a maintainer with
the right account; none can be done from a fork or by CI on its own.

## How the release workflow is locked

`.github/workflows/release.yml` runs only on a pushed `v*` tag or a manual "Run workflow".
On a tag it builds the wheel, sdist and skill zip, runs `twine check --strict`, and attaches
them to a **draft** GitHub release, which nobody outside the maintainers can see until it is
published by hand. The `pypi` job is skipped unless BOTH:

1. the repository variable `PYPI_PUBLISH` is set to `true` (Settings → Secrets and
   variables → Actions → Variables), and
2. the run is approved in the `pypi` environment, which must have **required reviewers**
   (Settings → Environments → `pypi`).

It uploads with PyPI trusted publishing (OIDC). No PyPI token is stored in the repository
and none should be added. `tests/test_workflows.py` fails if the file gains a `secrets.`
reference, stops making a draft, or loses the `PYPI_PUBLISH` / environment guard.

## Checklist (0.5.0: all NOT DONE)

### 1. Before tagging — NOT DONE

- [ ] `main` contains the release branch; CI is green on 3.11 to 3.14.
- [ ] Version agrees everywhere: `scripts/py/omnirank/__init__.py`,
      `scripts/py/pyproject.toml`, `.claude-plugin/plugin.json`,
      `scripts/node/package.json`, `CITATION.cff` (`version`, `date-released`) and the
      site JSON-LD (`docs/site/jsonld-plan.json`, then `scripts/build-site.py`).
      `tests/test_repo_docs.py::test_every_version_declaration_agrees` checks the first five.
- [ ] `CHANGELOG.md` has `## [0.5.0] - <date>` above an empty `## [Unreleased]`, and the
      compare links at the bottom are updated. Re-date it if the release day changes.
- [ ] `docs/RELEASE_NOTES_<version>.md` exists (the workflow refuses to make a release
      without it) and its "Not verified" list still matches `ROADMAP.md`.
- [ ] Local checks: `pytest`, `ruff check scripts/py`, `python scripts/sync-skills.py
      --check`, `python scripts/build-site.py --check`.

### 2. Tag — NOT DONE

```bash
git switch main && git pull --ff-only
git tag -a v0.5.0 -m "OmniRank 0.5.0"
git push origin v0.5.0
```

The workflow checks the tag matches the package version (a pre-release such as
`v0.5.0-rc1` is allowed and is marked as a pre-release).

### 3. GitHub release — NOT DONE

- [ ] Wait for the `Release` workflow; open the **draft** release it made.
- [ ] Check the attached files: `omnirank-0.5.0-py3-none-any.whl`,
      `omnirank-0.5.0.tar.gz`, `omnirank-skill-0.5.0.zip`, `omnirank-skill.zip`,
      `SHA256SUMS`, `og.png`. Compare `SHA256SUMS` with the workflow log.
- [ ] Download the wheel, install it in a fresh virtual environment and run
      `omnirank --version`, `omnirank --help`, `omnirank doctor`, `omnirank mcp --help`.
- [ ] Press "Publish release". The body comes from the release notes file.

### 4. PyPI — NOT DONE

One-time setup (a maintainer with the PyPI account):

- [ ] On PyPI, add a trusted publisher for project `omnirank`: owner `bemoshiur`,
      repository `OmniRank`, workflow `release.yml`, environment `pypi`. (For the very
      first upload use a "pending publisher".)
- [ ] In GitHub, create the `pypi` environment with required reviewers.
- [ ] Optionally rehearse on TestPyPI first with a separate environment and publisher.

Per release:

- [ ] Set the repository variable `PYPI_PUBLISH=true`, then re-run the `pypi` job of the
      tag's workflow run (or push the tag after setting it) and approve it.
- [ ] Check https://pypi.org/project/omnirank/ and `pip install omnirank==0.5.0` in a
      clean environment; then `uvx omnirank --version`.
- [ ] Set `PYPI_PUBLISH` back to `false` (or delete it).

Do not upload from a laptop with a token. If trusted publishing is unavailable, stop and
decide that as a maintainer; do not add a `PYPI_API_TOKEN` secret to this workflow.

### 5. GitHub Marketplace (the `OmniRank Sweep` Action) — NOT DONE

- [ ] Accept the Marketplace developer agreement on the owner account.
- [ ] Edit the published release, tick "Publish this Action to the GitHub Marketplace",
      choose categories and confirm `action.yml` name, description and branding.
- [ ] Optionally move a major tag (`v0`) so users can pin `bemoshiur/OmniRank@v0`;
      `docs/github-action.md` currently says `@main`.
- [ ] Check the SARIF upload shows in the Security tab of a real repository (UNVERIFIED so far).

### 6. GitHub Pages — NOT DONE

- [ ] `python scripts/build-site.py --check` passes on the tag.
- [x] Pages is enabled (Settings → Pages → Source: GitHub Actions) and
      `.github/workflows/pages.yml` deploys `docs/site/` on every change to it (done 2026-11-29).
- [ ] Open the live site and check the install page names 0.5.0.

### 7. After publishing — NOT DONE

- [ ] Update `ROADMAP.md` items 2 (PyPI), 5 (Marketplace) and 15 (Pages) with what was
      actually done.
- [ ] Announce only what is verified; follow `docs/launch-checklist.md`.
- [ ] Start the next `## [Unreleased]` entries.

## Local build without publishing

```bash
python -m pip install build twine
python -m build scripts/py --outdir dist/python   # dist/ is gitignored
python -m twine check --strict dist/python/*
./scripts/build-skill-zip.sh                       # dist/omnirank-skill-<version>.zip
```

Never run `twine upload` from a workstation for a real release.
