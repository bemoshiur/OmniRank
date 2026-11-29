"""Facts for `omnirank track` that go stale: LLM endpoints, default models, PRICES.

PRICES: VERIFY BEFORE RELYING. Every number below was read from the page named next to it
on ``CHECKED_ON`` (or, where marked UNVERIFIED, from a third-party page because the
official page did not show it). Providers change prices and retire models without notice.
OmniRank never fetches prices at run time. Override any engine's model and prices in
``omnirank.config.json`` under ``track.pricing`` (see docs/track.md); a model with no
price here and no override is refused for real runs (never guessed).

All money is US dollars. Token prices are per 1,000,000 tokens.
"""
from __future__ import annotations

CHECKED_ON = "2026-11-29"
PRICING_WARNING = ("Prices come from OmniRank's dated pricing table (checked "
                   f"{CHECKED_ON}); VERIFY BEFORE RELYING. Override them in "
                   "omnirank.config.json track.pricing.")

ENGINES = ("gemini", "anthropic", "openai", "perplexity")
ENGINE_ALIASES = {"claude": "anthropic", "google": "gemini", "chatgpt": "openai"}
ENGINE_LABELS = {"gemini": "Gemini (Google)", "anthropic": "Claude (Anthropic)",
                 "openai": "OpenAI", "perplexity": "Perplexity"}

# Keys come from the environment ONLY (the provider's own conventional variable names).
ENV_KEYS = {"gemini": "GEMINI_API_KEY", "anthropic": "ANTHROPIC_API_KEY",
            "openai": "OPENAI_API_KEY", "perplexity": "PERPLEXITY_API_KEY"}

# --- endpoints (key transport) ---------------------------------------------------------------
# Gemini: https://aistudio.google.com/docs/api-key (checked 2026-11-29): the documented curl
# sends `x-goog-api-key: KEY` as a header; a `key=` query parameter is NOT used by OmniRank.
# Path: https://aistudio.google.com/api-reference/generate-content
# `POST /v1beta/models/{model}:generateContent`.
GEMINI_HOST = "generativelanguage.googleapis.com"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
GEMINI_KEY_HEADER = "x-goog-api-key"
# Anthropic: https://platform.claude.com/docs/en/agents-and-tools/tool-use/web-search-tool
# (checked 2026-11-29): `x-api-key` header, `anthropic-version` header. The pages show both
# "2023-06-01" and "2026-10-21"; OmniRank sends the long-standing 2023-06-01, which the
# Messages API reference example uses.
ANTHROPIC_HOST = "api.anthropic.com"
ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_KEY_HEADER = "x-api-key"
ANTHROPIC_VERSION = "2023-06-01"
ANTHROPIC_WEB_SEARCH_TOOL = "web_search_20250305"     # basic search (no dynamic filtering)
ANTHROPIC_MAX_SEARCHES = 1                            # `max_uses`: bounds per-call search cost
# OpenAI: https://developers.openai.com/api/docs/guides/tools-web-search (checked
# 2026-11-29): `POST https://api.openai.com/v1/responses`, tool `{"type": "web_search"}`,
# citations as `url_citation` annotations. Bearer key.
OPENAI_HOST = "api.openai.com"
OPENAI_URL = "https://api.openai.com/v1/responses"
# Perplexity: https://docs.perplexity.ai/docs/sonar/models/sonar.md (checked 2026-11-29):
# `POST https://api.perplexity.ai/v1/sonar`, Bearer key, `citations` (URL list) and
# `search_results`. The page says "Sonar Chat Completions support ended on September 27,
# 2026" and that Sonar requests are being reformulated as Agent API requests: this client
# may need updating. The `usage` field is NOT shown on that page (UNVERIFIED shape:
# OpenAI-style `prompt_tokens`/`completion_tokens`).
PERPLEXITY_HOST = "api.perplexity.ai"
PERPLEXITY_URL = "https://api.perplexity.ai/v1/sonar"

ALLOWED_HOSTS = {"gemini": GEMINI_HOST, "anthropic": ANTHROPIC_HOST,
                 "openai": OPENAI_HOST, "perplexity": PERPLEXITY_HOST}

# Gemini grounding sources are redirect links on this host; the source domain is then
# taken from the chunk title (UNVERIFIED behaviour, observed in public examples).
GEMINI_REDIRECT_HOSTS = ("vertexaisearch.cloud.google.com",)

# --- default models -------------------------------------------------------------------------
DEFAULT_MODELS = {"gemini": "gemini-3.1-flash-lite", "anthropic": "claude-haiku-5-5",
                  "openai": "gpt-4.1-mini", "perplexity": "sonar"}

# --- pricing table: VERIFY BEFORE RELYING --------------------------------------------------
# input/output: USD per 1M tokens. per_search: USD per search/tool call the provider bills.
# per_request: USD per request (Perplexity request fee). search_input_tokens: input tokens
# ASSUMED per search for the estimate (search results billed as input).
PRICING: dict[str, dict[str, dict]] = {
    "gemini": {
        # https://aistudio.google.com/docs/pricing (checked 2026-11-29). Grounding with Google
        # Search on Gemini 3+: 5,000 free searches/month shared, then $14 per 1,000. The
        # estimate ignores the free tier (assumes every search is billed).
        "gemini-3.1-flash-lite": {"input": 0.25, "output": 1.50, "per_search": 0.014,
                                  "per_request": 0.0, "search_input_tokens": 0,
                                  "source": "https://aistudio.google.com/docs/pricing",
                                  "checked_on": CHECKED_ON, "verified": True},
        "gemini-3-flash-preview": {"input": 0.50, "output": 3.00, "per_search": 0.014,
                                   "per_request": 0.0, "search_input_tokens": 0,
                                   "source": "https://aistudio.google.com/docs/pricing",
                                   "checked_on": CHECKED_ON, "verified": True},
    },
    "anthropic": {
        # https://platform.claude.com/docs/en/about-claude/pricing (checked 2026-11-29):
        # Claude Haiku 5.5 $0.10 in / $0.50 out per MTok for prompts up to 100,000 tokens;
        # web search $10 per 1,000 searches; search results count as input tokens.
        "claude-haiku-5-5": {"input": 0.10, "output": 0.50, "per_search": 0.010,
                             "per_request": 0.0, "search_input_tokens": 10_000,
                             "source": "https://platform.claude.com/docs/en/about-claude/pricing",
                             "checked_on": CHECKED_ON, "verified": True},
        "claude-sonnet-5-5": {"input": 2.00, "output": 10.00, "per_search": 0.010,
                              "per_request": 0.0, "search_input_tokens": 10_000,
                              "source": "https://platform.claude.com/docs/en/about-claude/pricing",
                              "checked_on": CHECKED_ON, "verified": True},
    },
    "openai": {
        # https://developers.openai.com/api/docs/pricing (checked 2026-11-29): gpt-4.1-mini
        # $0.40 in / $1.60 out; web search $10 per 1,000 calls; for gpt-4.1-mini search
        # content is billed as a fixed block of 8,000 input tokens per call.
        "gpt-4.1-mini": {"input": 0.40, "output": 1.60, "per_search": 0.010,
                         "per_request": 0.0, "search_input_tokens": 8_000,
                         "source": "https://developers.openai.com/api/docs/pricing",
                         "checked_on": CHECKED_ON, "verified": True,
                         "note": "UNVERIFIED: whether usage.input_tokens already includes the 8,000-token search block is not documented; the actual cost uses usage as reported"},
    },
    "perplexity": {
        # UNVERIFIED: Perplexity's own pricing page did not show Sonar prices on 2026-11-29.
        # Third-party summaries (requesty.ai, activepieces.com) give $1/$1 per MTok and a
        # request fee of $5/$8/$12 per 1,000 by search context size; the estimate assumes
        # the HIGHEST fee ($12 per 1,000) because the context size used is not confirmed.
        "sonar": {"input": 1.00, "output": 1.00, "per_search": 0.0, "per_request": 0.012,
                  "search_input_tokens": 0,
                  "source": "UNVERIFIED third-party: https://www.requesty.ai/model/perplexity/sonar",
                  "checked_on": CHECKED_ON, "verified": False},
    },
}

# --- estimate assumptions (documented in docs/track.md) ------------------------------------
DEFAULT_MAX_OUTPUT_TOKENS = 800       # sent to every engine as the output cap
BYTES_PER_TOKEN = 2                   # [heuristic] input tokens ~ UTF-8 bytes / 2 (Bengali
                                      # text is 3 bytes per character, so this over-counts
                                      # Latin text and is roughly 1.5 tokens per Bengali char)
REQUEST_OVERHEAD_TOKENS = {           # tool definitions / tool system prompt, assumed
    "gemini": 50, "anthropic": 600, "openai": 200, "perplexity": 50}
ASSUMED_SEARCHES_PER_CALL = 1         # Anthropic is capped at 1 (max_uses); others are not
DEFAULT_MAX_COST_USD = 1.00
MAX_COST_HARD_LIMIT_USD = 1000.0

# --- Bengali case suffixes ([heuristic], UNVERIFIED) ---------------------------------------
# Bengali attaches case endings and particles directly to a name, without a space:
# অ্যাকমির (genitive), অ্যাকমিকে (objective), অ্যাকমিতে / অ্যাকমিয় (locative), অ্যাকমিও (also),
# অ্যাকমিই (emphatic), plural/classifier forms. A mention of a Bengali name may be followed by
# ONE of these endings and then a word boundary; anything else (অ্যাকমিওলজি) is not a mention.
# The list is a hand-made heuristic from common Bengali grammar, not from a dictionary or
# a morphological analyser, and was not checked against a corpus. It is applied only when
# the name ends in a Bengali-script character; Latin names stay strict whole-word matches.
BENGALI_SUFFIXES_CHECKED_ON = CHECKED_ON
BENGALI_SUFFIXES_NOTE = ("[heuristic] hand-made list of common Bengali case endings and "
                         "particles; UNVERIFIED against a corpus")
BENGALI_SUFFIXES = ("র", "ের", "এর", "কে", "রে", "তে", "ে", "য়", "য়ে", "এ", "দের", "রা",
                    "ও", "ই", "টি", "টা", "টির", "টার", "গুলো", "গুলি", "গুলোর", "গুলির")

# --- Search Console history ------------------------------------------------------------------
# Search Console data arrives with a delay of a few days; the default window ends this many
# days before today. ASSUMPTION (UNVERIFIED as an exact figure): Google's help describes the
# delay only as "a few days"; use --end to choose the end date yourself.
GSC_DATA_LAG_DAYS = 3
GSC_MAX_DAYS = 480                    # Search Console keeps about 16 months of data
GSC_TOP_ROWS = 1000                   # queries / pages kept per snapshot (top by clicks)
