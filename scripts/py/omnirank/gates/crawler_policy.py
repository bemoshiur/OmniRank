"""The `crawler-policy` finding family: what robots.txt currently does per AI-crawler category.

Informational by design. Per-category findings are `info` (they cost no score and can never
fail a build); `geo.crawler-policy.mismatch` is a `warning` that exists only when the owner
stated a choice in config (`crawlerPolicy`) and robots.txt does not match it. Nothing here
recommends allowing or blocking: the text shows what each choice costs and says the choice
is the owner's. See `omnirank.crawlers` for the dated taxonomy and the parsing rules.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import httpx

from .. import crawlers
from ..config import Config
from ..fetch import fetch
from ..report import Finding, NotEvaluated

GATE = "crawler-policy"


@dataclass
class PolicyResult:
    findings: list[Finding] = field(default_factory=list)
    not_evaluated: list[NotEvaluated] = field(default_factory=list)
    analysis: dict | None = None
    robots_text: str | None = None
    choices: dict[str, str] = field(default_factory=dict)
    mismatches: list[dict] = field(default_factory=list)

    def to_report(self) -> dict | None:
        if self.analysis is None:
            return None
        return crawlers.report_dict(self.analysis, self.choices, self.mismatches)


def _f(id_: str, severity: str, url: str, observed: str, expected: str, fix: str) -> Finding:
    return Finding(id=id_, severity=severity, layer="geo", url=url, gate=GATE,
                   observed=observed, expected=expected, fix=fix)  # type: ignore[arg-type]


def run(client: httpx.Client, config: Config) -> PolicyResult:
    site = config.site_url
    url = f"{site}/robots.txt"
    result = PolicyResult(choices=crawlers.policy_from_config(config.crawler_policy))
    got = fetch(client, url)
    if got.ok:
        text = got.text
    elif 400 <= got.status < 500:           # RFC 9309: unavailable robots.txt = no restrictions
        text = None
    else:                                    # unreachable, redirected, or a server error
        result.not_evaluated.append(NotEvaluated(
            gate=GATE, reason="page-unreachable", site=site))
        return result
    result.robots_text = text
    a = crawlers.analyse(text)
    result.analysis = a
    result.mismatches = crawlers.intent_mismatches(a, result.choices)

    for c in a["categories"]:
        info = crawlers.TRADEOFFS[c["id"]]
        mine = result.choices.get(c["id"])
        toks = ", ".join(f"{t['token']} [{t['marker']}]" for t in c["tokens"])
        extra = (f" (robots.txt was cut at the {a['truncated_by']} cap)" if a["truncated"]
                 else "")
        if a.get("unparseable"):
            extra += f" (not evaluated: {a['unparseable']})"
        result.findings.append(_f(
            f"geo.crawler-policy.{crawlers.CATEGORY_FINDING_SUFFIX[c['id']]}", "info", url,
            f"{info['label']}: robots.txt says {c['state']}{extra}. Tokens: {toks}",
            (f"your configured choice: {mine}" if mine else
             "an owner decision per category; no choice recorded (config `crawlerPolicy`)"),
            f"If allowed: {info['if_allowed']} If blocked: {info['if_blocked']} "
            f"OmniRank does not recommend either: the choice is yours. {crawlers.ADVISORY_NOTE}"))
    for m in result.mismatches:
        result.findings.append(_f(
            "geo.crawler-policy.mismatch", "warning", url,
            f"{m['category']}: robots.txt does not match your choice to {m['choice']}: "
            f"{m['detail']}",
            f"robots.txt matching your configured choice for {m['category']}: {m['choice']}",
            "Either update robots.txt, or change `crawlerPolicy` if your intent changed; "
            "`omnirank sweep --crawler-snippet` prints a robots.txt snippet for your choices "
            f"(stdout only). {crawlers.ADVISORY_NOTE}"))
    return result
