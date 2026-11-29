"""Regression notifications: GitHub issue and Slack webhook (the only network code here).

* Both are WRITES: they go through ``connect.confirm`` (the request is printed, dry run by
  default, ``--send`` plus a prompt or ``--yes``, refusal on a non-terminal, action log).
* Credentials come from the environment only (``GITHUB_TOKEN``, ``OMNIRANK_SLACK_WEBHOOK``),
  are registered with ``redact()`` and never appear in output, logs or URLs we print.
* Requests go through the shared ``ApiClient``: exact host allow-list, no redirects, no
  retries (a retried POST could open a second issue).
* Text from audited pages is untrusted: Markdown puts it in code spans (no @mentions, no
  HTML), Slack text is entity-escaped (no ``<!channel>``).
"""
from __future__ import annotations

import re
from collections.abc import Callable

import httpx

from ..connect.confirm import WriteAction
from ..connect.http import ApiClient
from ..connect.secrets import env_secret
from .delta import Delta
from .model import clean
from .render import md_code, md_text

MAX_BODY = 60_000          # GitHub rejects issue bodies above 65,536 characters
MAX_LISTED = 25
MAX_SLACK = 3000
GITHUB_HOST = "api.github.com"
SLACK_HOST = "hooks.slack.com"
ENV_GITHUB = "GITHUB_TOKEN"
ENV_REPO = "GITHUB_REPOSITORY"
ENV_SLACK = "OMNIRANK_SLACK_WEBHOOK"
_REPO = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}")
_WEBHOOK = re.compile(r"https://hooks\.slack\.com/services/[A-Za-z0-9_-]{1,40}/"
                      r"[A-Za-z0-9_-]{1,40}/[A-Za-z0-9_-]{1,60}")

# Tests (and nothing else) may set this to build the httpx client used for sends.
HTTP_FACTORY: Callable[[], httpx.Client] | None = None


class NotifyError(Exception):
    pass


def should_notify(d: Delta) -> bool:
    return d.previous is not None and d.has_regression


def validate_repo(value: str) -> str:
    if not isinstance(value, str) or not _REPO.fullmatch(value) \
            or any(part in (".", "..") for part in value.split("/")):
        raise NotifyError("repository must look like owner/name (letters, digits, . _ -)")
    return value


def validate_webhook(value: str) -> str:
    if not isinstance(value, str) or not _WEBHOOK.fullmatch(value):
        raise NotifyError("the Slack webhook must be exactly "
                          "https://hooks.slack.com/services/<T>/<B>/<token>")
    return value


def webhook_from_env() -> str:
    value = env_secret(ENV_SLACK)
    if value is None:
        raise NotifyError(f"{ENV_SLACK} is not set; export the Slack incoming-webhook URL "
                          "in that environment variable (it is never read from a file or flag)")
    return validate_webhook(value)


def repo_from_env() -> str:
    import os
    return validate_repo(os.environ.get(ENV_REPO, "").strip())


def issue_title(d: Delta) -> str:
    n = len(d.regressions)
    what = f"{n} new finding(s)" if n else "score drop"
    return clean(f"OmniRank monitor: regression ({what}) on {d.current['site']}", 200)


RESERVE = 450            # room kept for the score table, the footer and the truncation line
FOOTER = ("Opened by a scheduled run. Findings are automated checks on sampled "
          "URLs, not a ranking or citation guarantee.")


def issue_body(d: Delta) -> str:
    """Markdown issue body. The size cap is applied per ITEM: an item (all its lines) is
    added whole or not at all, so a code span is never cut open and untrusted text can
    never become live Markdown. Omitted items are counted in a closing line."""
    cur, prev = d.current, d.previous
    head = [f"# Regression detected on {md_code(cur['site'])}", ""]
    if prev is None:
        head.append("No previous run to compare with.")
    else:
        head.append(f"Compared with the previous run: {len(d.new_findings)} new finding(s), "
                    f"{len(d.resolved)} resolved.")
    budget = MAX_BODY - RESERVE
    used = len("\n".join(head)) + 1
    omitted = 0
    out: list[str] = list(head)

    def add_items(blocks: list[str]) -> None:
        nonlocal used, omitted
        for i, block in enumerate(blocks):
            if i >= MAX_LISTED or used + len(block) + 1 > budget:
                omitted += len(blocks) - i
                return
            out.append(block)
            used += len(block) + 1

    out += ["", "## New regressions", ""]
    reg = d.regressions
    if not reg:
        out.append("None. The score of at least one layer dropped (below).")
    add_items([(f"- **{f['severity']}** {md_code(f['id'])} · {md_text(f['layer'])} · "
                f"{md_code(f['url'])}\n  - observed: {md_code(f['observed'])}\n"
                f"  - fix: {md_code(f['fix'])}") for f in reg])
    out += ["", "## Score changes", "", "| Layer | Before | After | Change |",
            "| --- | ---: | ---: | ---: |"]
    changed = [(layer, c) for layer, c in sorted(d.score_changes.items()) if c]
    for layer, change in changed[:20]:
        out.append(f"| {md_text(layer)} | {prev['score'][layer] if prev else ''} | "
                   f"{cur['score'][layer]} | {change:+d} |")
    if not changed:
        out.append("| (no layer score changed) |  |  |  |")
    if d.new_not_evaluated:
        out += ["", "## Newly not evaluated", "",
                "These gates could not run this time. They did not pass.", ""]
        add_items([f"- {md_code(e['gate'])} {md_code(e['reason'])} {md_code(e['target'])}"
                   for e in d.new_not_evaluated])
    if omitted:
        out += ["", (f"truncated: {omitted} more item(s) not shown (size limit); "
                     "see the full report.")]
    out += ["", "---", FOOTER]
    body = "\n".join(out) + "\n"
    if len(body) > MAX_BODY:        # pathological: even the fixed parts do not fit
        body = "\n".join([*head, "", ("truncated: the details do not fit in an issue body; "
                                      "see the full report."), "", "---", FOOTER])[:MAX_BODY] + "\n"
    return body


def _slack_escape(text: object) -> str:
    return clean(text, 300).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def slack_text(d: Delta) -> str:
    lines = [(f"Regression on {_slack_escape(d.current['site'])}: "
              f"{len(d.regressions)} new error/warning finding(s).")]
    for f in d.regressions[:10]:
        lines.append(f"- {f['severity']} {_slack_escape(f['id'])} "
                     f"{_slack_escape(f['url'])}")
    for layer, change in sorted(d.score_drops.items()):
        lines.append(f"- {_slack_escape(layer)} score {change:+d}")
    return "\n".join(lines)[:MAX_SLACK]


def github_action(repo: str, title: str, body: str) -> WriteAction:
    repo = validate_repo(repo)
    return WriteAction(
        connector="github", action="open-issue", method="POST",
        url=f"https://{GITHUB_HOST}/repos/{repo}/issues",
        summary=f"Open a GitHub issue in {repo}: {clean(title, 120)}",
        body={"title": title, "body": body}, scopes=("issues: write",))


def slack_action(webhook: str, text: str) -> WriteAction:
    return WriteAction(connector="slack", action="post-message", method="POST",
                       url=validate_webhook(webhook),
                       summary="Post a regression notice to a Slack incoming webhook",
                       body={"text": text})


def _http() -> httpx.Client | None:
    return HTTP_FACTORY() if HTTP_FACTORY else None


def execute_github(action: WriteAction, http: httpx.Client | None = None) -> dict:
    token = env_secret(ENV_GITHUB)
    if token is None:
        raise NotifyError(f"{ENV_GITHUB} is not set; in GitHub Actions pass "
                          "`env: GITHUB_TOKEN: ${{ github.token }}` with `issues: write`")
    client = ApiClient(lambda: token, http=http or _http(), allowed_hosts=[GITHUB_HOST],
                       max_retries=0,
                       extra_headers={"Accept": "application/vnd.github+json",
                                      "X-GitHub-Api-Version": "2022-11-28"},
                       auth_hint="the token needs `issues: write` on this repository")
    out = client.request("POST", action.url, json_body=action.body)
    return {k: out[k] for k in ("number", "html_url") if k in out}


def execute_slack(action: WriteAction, http: httpx.Client | None = None) -> dict:
    client = ApiClient(None, http=http or _http(), allowed_hosts=[SLACK_HOST], max_retries=0)
    return client.request("POST", action.url, json_body=action.body, auth=False, raw=True)
