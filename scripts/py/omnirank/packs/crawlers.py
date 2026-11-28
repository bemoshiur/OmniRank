"""A deliberately small AI-crawler taxonomy for the product pack (training / search /
user-triggered), the tradeoff of each category, and a robots.txt snippet from the owner's
own choices.

THIS TABLE IS UNVERIFIED. It was written offline, from vendor documentation as the author
remembered it. Every entry carries the vendor's documentation URL and ``verified=False`` /
``checked_on=None``; confirm the token at the source before you rely on it. Slice 4 of the
roadmap builds the full, dated crawler taxonomy; this is only enough to show the choice.

OmniRank never recommends allowing or blocking a category. It shows what each choice costs
and lets the owner pick, per category. The snippet is returned as text for stdout and is
never written to a file by the pack.
"""
from __future__ import annotations

from dataclasses import dataclass

from .model import PackError

TABLE_CHECKED_ON: str | None = None      # nobody has verified the table against live docs
CATEGORIES = ("training", "search", "user")
DISCLAIMER = (
    "OmniRank does not recommend allowing or blocking any category: each choice has a cost "
    "and a benefit that depend on your goals, and the choice is yours, per category. "
    "robots.txt is a request that well-behaved crawlers honour; it is not access control."
)


@dataclass(frozen=True)
class Crawler:
    token: str
    vendor: str
    category: str
    source: str
    checked_on: str | None = None
    verified: bool = False
    note: str = ""


_OPENAI = "https://platform.openai.com/docs/bots"
_ANTHROPIC = ("https://support.anthropic.com/en/articles/8896518-does-anthropic-crawl-data-"
              "from-the-web-and-how-can-site-owners-block-the-crawler")
_PERPLEXITY = "https://docs.perplexity.ai/guides/bots"

CRAWLERS: tuple[Crawler, ...] = (
    Crawler("GPTBot", "OpenAI", "training", _OPENAI),
    Crawler("OAI-SearchBot", "OpenAI", "search", _OPENAI),
    Crawler("ChatGPT-User", "OpenAI", "user", _OPENAI),
    Crawler("ClaudeBot", "Anthropic", "training", _ANTHROPIC),
    Crawler("Claude-SearchBot", "Anthropic", "search", _ANTHROPIC),
    Crawler("Claude-User", "Anthropic", "user", _ANTHROPIC),
    Crawler("Google-Extended", "Google", "training",
            "https://developers.google.com/search/docs/crawling-indexing/overview-google-crawlers",
            note="a robots.txt control token, not a separate crawler; its scope is defined by "
                 "the vendor, so read the source before relying on it"),
    Crawler("PerplexityBot", "Perplexity", "search", _PERPLEXITY),
    Crawler("Perplexity-User", "Perplexity", "user", _PERPLEXITY),
    Crawler("CCBot", "Common Crawl", "training", "https://commoncrawl.org/ccbot",
            note="builds an open web dataset that others use; training use is indirect"),
    Crawler("Applebot-Extended", "Apple", "training", "https://support.apple.com/en-us/119829",
            note="a robots.txt control token, not a separate crawler"),
)

TRADEOFFS = {
    "training": {
        "label": "Training and dataset crawlers",
        "what": "collect pages to train or improve AI models, or to build datasets used for that",
        "if_allowed": "Your public pages may become part of model training data; you keep no "
                      "say over that crawler's later collection.",
        "if_blocked": "That crawler is asked not to collect your pages from now on. It does "
                      "not remove what was already collected and does not stop other collectors.",
        "caveats": "Some tokens (Google-Extended, Applebot-Extended) are control tokens whose "
                   "exact scope the vendor defines; blocking training says nothing about the "
                   "same vendor's search or user-triggered fetchers.",
    },
    "search": {
        "label": "AI search and retrieval crawlers",
        "what": "index pages so a product can retrieve and cite them in its answers",
        "if_allowed": "Your pages can be retrieved and may be cited or linked in that "
                      "product's answers. OmniRank cannot say how often, or that traffic "
                      "changes.",
        "if_blocked": "Your pages are not added to that product's retrieval index, so they "
                      "cannot be cited from it; any referral traffic from it is also not "
                      "available.",
        "caveats": "A separate token usually governs the same vendor's training and "
                   "user-triggered crawlers: choosing here does not choose there.",
    },
    "user": {
        "label": "User-triggered fetchers",
        "what": "open one page because a person asked an assistant to read it",
        "if_allowed": "An assistant can read your page when a person points it at the page.",
        "if_blocked": "Assistants that honour robots.txt for user-initiated fetches will not "
                      "read your page on request; vendors differ on whether they honour it "
                      "for these fetches at all (unverified here).",
        "caveats": "Because a person initiated the request, some vendors treat these "
                   "differently from automatic crawling. Check each vendor's documentation.",
    },
}
VALID_CHOICES = ("allow", "block")


def tokens_for(category: str) -> list[Crawler]:
    return [c for c in CRAWLERS if c.category == category]


def validate_choices(choices: dict | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for cat, choice in (choices or {}).items():
        if cat not in CATEGORIES:
            raise PackError(f"unknown crawler category {cat!r}; choose from "
                            f"{', '.join(CATEGORIES)}")
        if choice not in VALID_CHOICES:
            raise PackError(f"choice for {cat!r} must be 'allow' or 'block', got {choice!r}")
        out[cat] = choice
    return out


def star_rules(robots_text: str | None) -> list[str]:
    """The Allow/Disallow lines of the site's own ``User-agent: *`` group(s), verbatim."""
    rules: list[str] = []
    if not robots_text:
        return rules
    in_star = False
    in_agents = False
    for raw in robots_text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        field, _, value = line.partition(":")
        field, value = field.strip().lower(), value.strip()
        if field == "user-agent":
            if not in_agents:
                in_star = False
            in_agents = True
            in_star = in_star or value == "*"
        else:
            in_agents = False
            if in_star and field in ("allow", "disallow") and value:
                rules.append(f"{field.capitalize()}: {value}")
    return rules


def render_snippet(choices: dict | None, robots_text: str | None = None) -> str | None:
    """robots.txt groups for the categories the owner chose, as text. Nothing is written.

    A crawler with its own group ignores the ``*`` group entirely (RFC 9309), so an "allow"
    group that only said ``Allow: /`` would silently lift the site's existing ``*``
    restrictions for that crawler. Allow groups therefore repeat the site's own ``*`` rules.
    """
    chosen = validate_choices(choices)
    if not chosen:
        return None
    inherited = star_rules(robots_text)
    lines = [
        "# Generated by `omnirank pack product` from YOUR per-category choices; stdout only.",
        "# The crawler tokens come from an UNVERIFIED offline table: confirm each token at its",
        "# source URL before you publish this. Categories you did not choose have no rule.",
        "# WARNING: a crawler with its own group ignores the `*` (all crawlers) group, so a group",
        "# below would override your existing * restrictions for that crawler. Allow groups",
        "# repeat the * rules found in your robots.txt"
        + ("" if robots_text is not None else " (none was found: check this by hand)") + ".",
        "",
    ]
    for cat in CATEGORIES:
        if cat not in chosen:
            continue
        if chosen[cat] == "block":
            rules = ["Disallow: /"]
        else:
            rules = inherited or ["Allow: /"]
        lines.append(f"# {cat}: {chosen[cat]} (your choice)")
        lines += [f"User-agent: {c.token}" for c in tokens_for(cat)]
        lines += [*rules, ""]
    return "\n".join(lines)


def _explicit_agents(robots_text: str) -> set[str]:
    agents: set[str] = set()
    for raw in robots_text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        field, _, value = line.partition(":")
        if field.strip().lower() == "user-agent":
            agents.add(value.strip().casefold())
    return agents


def describe(robots_text: str | None, robots_file: str | None) -> dict:
    """The per-category tradeoffs plus what the project's robots.txt does for each token."""
    from .. import robots

    explicit = _explicit_agents(robots_text) if robots_text is not None else set()
    cats = []
    for cat in CATEGORIES:
        toks = []
        for c in tokens_for(cat):
            if robots_text is None:
                state = "no robots.txt in the project (it may be generated at build time)"
            else:
                verdict = robots.disallowed_urls(robots_text, ["https://probe.invalid/"], c.token)
                has_group = c.token.casefold() in explicit
                if not verdict.evaluated:
                    state = f"not evaluated ({verdict.reason}); read robots.txt by hand"
                else:
                    blocked = bool(verdict.disallowed)
                    where = "explicit group" if has_group else "no explicit group (follows *)"
                    state = f"{where}; site root {'blocked' if blocked else 'allowed'}"
            toks.append({"token": c.token, "vendor": c.vendor, "verified": c.verified,
                         "checked_on": c.checked_on, "source": c.source, "note": c.note,
                         "state": state})
        info = TRADEOFFS[cat]
        cats.append({"id": cat, "label": info["label"], "what": info["what"],
                     "if_allowed": info["if_allowed"], "if_blocked": info["if_blocked"],
                     "caveats": info["caveats"], "owner_decides": True, "tokens": toks})
    return {"disclaimer": DISCLAIMER, "table_verified": False,
            "table_checked_on": TABLE_CHECKED_ON,
            "table_note": "unverified: built offline from vendor documentation as remembered; "
                          "confirm each token at its source URL",
            "robots_file": robots_file, "categories": cats}
