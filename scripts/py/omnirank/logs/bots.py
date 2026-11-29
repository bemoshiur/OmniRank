"""AI-crawler classification for access logs.

All access to the crawler taxonomy goes through ``taxonomy()``. It reads the dated taxonomy
(``omnirank/crawlers.py`` + ``data/ai_crawlers.json``); each entry keeps its own ``verified``
flag and ``checked_on`` date, so unverified tokens stay visibly unverified.

A user-agent string is a CLAIM: anyone can send ``GPTBot`` in a request. Matching here only
says which crawler a request claims to be; ``ipranges`` can check the claim against IP
ranges the operator publishes.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

PURPOSES = ("training", "search", "user-fetch")
MAX_UA_CHARS = 2048                 # only this much of a user-agent is searched
_PURPOSE = {"training": "training", "search": "search", "user": "user-fetch"}


@dataclass(frozen=True)
class Bot:
    token: str
    vendor: str
    purpose: str
    source: str
    verified: bool
    checked_on: str | None


def taxonomy() -> tuple[Bot, ...]:
    """THE adapter to the crawler taxonomy (one place to switch to the dated table).

    robots.txt control tokens (Google-Extended, Applebot-Extended) are left out: they never
    appear in a User-Agent header, so they cannot be seen in a log. Reference crawlers
    (classic search engines, outside the AI policy) are left out too."""
    from .. import crawlers
    return tuple(Bot(c.token, c.operator, _PURPOSE[c.category], c.source_url, c.verified,
                     c.checked_on)
                 for c in crawlers.CRAWLERS if not c.control_token and c.scope == "ai")


def taxonomy_checked_on() -> str | None:
    from .. import crawlers
    return crawlers.TABLE_CHECKED_ON


@lru_cache(maxsize=1)
def _matcher() -> tuple[re.Pattern, dict[str, Bot]]:
    table = taxonomy()
    by_lower = {b.token.lower(): b for b in table}
    alternatives = "|".join(re.escape(t) for t in sorted(by_lower, key=len, reverse=True))
    pattern = re.compile(rf"(?:^|(?<=[\s(;,]))(?:{alternatives})(?=[/;),\s]|$)",
                         re.IGNORECASE)
    return pattern, by_lower


def classify(user_agent: str) -> Bot | None:
    """The AI crawler a user-agent string claims to be, or None. Case-insensitive, and only
    as a PRODUCT token: at the start or after whitespace, ``(``, ``;`` or ``,``, and followed
    by ``/``, ``;``, ``)``, ``,``, whitespace or the end. So ``NotGPTBot``, ``x_GPTBot``,
    ``GPTBot-Image``, ``Claude-UserX``, ``foo=GPTBot`` and a token inside a URL or e-mail
    address (``https://x/notes/gptbot``, ``+claudebot@anthropic.com``) do not match."""
    if not user_agent:
        return None
    pattern, by_lower = _matcher()
    m = pattern.search(user_agent[:MAX_UA_CHARS])
    return by_lower[m.group(0).lower()] if m else None
