"""BYOK REST clients for Gemini, Claude (Anthropic), OpenAI and Perplexity.

* Keys come from the environment only (``constants.ENV_KEYS``) and are registered with
  ``redact()`` the moment they are read.
* Gemini and Anthropic keys travel in a request HEADER (``x-goog-api-key`` /
  ``x-api-key``); OpenAI and Perplexity use ``Authorization: Bearer``. No key is ever put
  in a URL.
* Each client may only talk to its provider's host (``ApiClient(allowed_hosts=...)``),
  never follows redirects, and every generation call is sent ONCE (``max_retries=0``): a
  generation POST costs money, so a 429/5xx is reported, not retried.
* Parsing is defensive: a missing or odd field yields an empty text / ``None`` usage /
  ``None`` citations, never a guess. ``cited_domains`` is ``None`` when the response has no
  citation structure at all (the report then says "n/a"), and a list (possibly empty)
  when it does.
"""
from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import quote

from ..connect.http import ApiClient, ApiError
from ..connect.secrets import env_secret
from . import constants as C
from .analysis import domain_of

MAX_TEXT_CHARS = 200_000
MAX_BYTES = 5_000_000
TIMEOUT = 90.0
AUTH_STATUSES = frozenset({401, 403})
LLM_AUTH_HINT = ("check the API key in the environment variable, that it is active and "
                 "has billing enabled, and that the model is available to this account")


@dataclass
class Answer:
    text: str
    usage: dict | None
    cited_domains: list[str] | None


def key_from_env(engine: str) -> str | None:
    return env_secret(C.ENV_KEYS[engine])


def endpoint(engine: str, model: str) -> str:
    if engine == "gemini":
        return C.GEMINI_URL.format(model=quote(model, safe=""))
    return {"anthropic": C.ANTHROPIC_URL, "openai": C.OPENAI_URL,
            "perplexity": C.PERPLEXITY_URL}[engine]


def make_client(engine: str, key: str, **kw) -> ApiClient:
    common = {"allowed_hosts": [C.ALLOWED_HOSTS[engine]], "auth_hint": LLM_AUTH_HINT,
              "timeout": TIMEOUT, "max_bytes": MAX_BYTES, "max_retries": 0, **kw}
    if engine == "gemini":
        return ApiClient(None, header_credential=(C.GEMINI_KEY_HEADER, lambda: key), **common)
    if engine == "anthropic":
        return ApiClient(None, header_credential=(C.ANTHROPIC_KEY_HEADER, lambda: key),
                         extra_headers={"anthropic-version": C.ANTHROPIC_VERSION}, **common)
    return ApiClient(lambda: key, **common)


def request_body(engine: str, model: str, prompt: str, max_output: int) -> dict:
    if engine == "gemini":
        return {"contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "tools": [{"google_search": {}}],
                "generationConfig": {"maxOutputTokens": max_output}}
    if engine == "anthropic":
        return {"model": model, "max_tokens": max_output,
                "messages": [{"role": "user", "content": prompt}],
                "tools": [{"type": C.ANTHROPIC_WEB_SEARCH_TOOL, "name": "web_search",
                           "max_uses": C.ANTHROPIC_MAX_SEARCHES}]}
    if engine == "openai":
        return {"model": model, "input": prompt, "tools": [{"type": "web_search"}],
                "max_output_tokens": max_output}
    return {"model": model, "messages": [{"role": "user", "content": prompt}],
            "max_tokens": max_output}


def ask(engine: str, client: ApiClient, model: str, prompt: str,
        max_output: int) -> tuple[dict, Answer]:
    """One generation call (sent once). Returns the raw JSON and the parsed answer."""
    data = client.request("POST", endpoint(engine, model),
                          json_body=request_body(engine, model, prompt, max_output),
                          max_retries=0)
    return data, parse(engine, data)


def is_auth_error(exc: BaseException) -> bool:
    return isinstance(exc, ApiError) and exc.status in AUTH_STATUSES


# --- parsing ----------------------------------------------------------------------------------

def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 \
        else None


def _usage(tin: object, tout: object, searches: int) -> dict | None:
    tin, tout = _int(tin), _int(tout)
    if tin is None or tout is None:
        return None
    return {"input_tokens": tin, "output_tokens": tout, "searches": searches}


def _list(value: object) -> list:
    return value if isinstance(value, list) else []


def _dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _domains(urls: list) -> list[str]:
    out: list[str] = []
    for u in urls:
        d = domain_of(u)
        if d and d not in out:
            out.append(d)
    return out


def _cap(text: str) -> str:
    return text[:MAX_TEXT_CHARS]


def _gemini(data: dict) -> Answer:
    cands = _list(data.get("candidates"))
    cand = _dict(cands[0]) if cands else {}
    text = "".join(p.get("text") for p in _list(_dict(cand.get("content")).get("parts"))
                   if isinstance(p, dict) and isinstance(p.get("text"), str))
    gm = cand.get("groundingMetadata")
    cited = None
    searches = 0
    if isinstance(gm, dict):
        urls = []
        for chunk in _list(gm.get("groundingChunks")):
            web = _dict(_dict(chunk).get("web"))
            uri = web.get("uri")
            host = domain_of(uri)
            if host is not None and host in C.GEMINI_REDIRECT_HOSTS:
                title = web.get("title")
                uri = f"https://{title}/" if isinstance(title, str) and "/" not in title \
                    else None
            urls.append(uri)
        cited = _domains(urls)
        searches = len(_list(gm.get("webSearchQueries")))
    um = _dict(data.get("usageMetadata"))
    out_tokens = _int(um.get("candidatesTokenCount"))
    thoughts = _int(um.get("thoughtsTokenCount")) or 0
    usage = _usage(um.get("promptTokenCount"),
                   None if out_tokens is None else out_tokens + thoughts, searches)
    return Answer(_cap(text), usage, cited)


def _anthropic(data: dict) -> Answer:
    parts, urls, has_cit = [], [], False
    for block in _list(data.get("content")):
        if not isinstance(block, dict):
            continue
        if block.get("type") == "web_search_tool_result":
            has_cit = True
        if block.get("type") == "text" and isinstance(block.get("text"), str):
            parts.append(block["text"])
            for c in _list(block.get("citations")):
                has_cit = True
                urls.append(_dict(c).get("url"))
    u = _dict(data.get("usage"))
    searches = _int(_dict(u.get("server_tool_use")).get("web_search_requests")) or 0
    return Answer(_cap("".join(parts)), _usage(u.get("input_tokens"), u.get("output_tokens"),
                                              searches), _domains(urls) if has_cit else None)


def _openai(data: dict) -> Answer:
    parts, urls, has_cit, searches = [], [], False, 0
    for item in _list(data.get("output")):
        if not isinstance(item, dict):
            continue
        if item.get("type") == "web_search_call":
            searches += 1
            has_cit = True
        if item.get("type") != "message":
            continue
        for c in _list(item.get("content")):
            c = _dict(c)
            if c.get("type") == "output_text" and isinstance(c.get("text"), str):
                parts.append(c["text"])
                for a in _list(c.get("annotations")):
                    a = _dict(a)
                    if a.get("type") == "url_citation":
                        has_cit = True
                        urls.append(a.get("url"))
    u = _dict(data.get("usage"))
    return Answer(_cap("".join(parts)), _usage(u.get("input_tokens"), u.get("output_tokens"),
                                              searches), _domains(urls) if has_cit else None)


def _perplexity(data: dict) -> Answer:
    choices = _list(data.get("choices"))
    msg = _dict(_dict(choices[0]).get("message")) if choices else {}
    text = msg.get("content") if isinstance(msg.get("content"), str) else ""
    cited = None
    if isinstance(data.get("citations"), list) or isinstance(data.get("search_results"), list):
        urls = list(_list(data.get("citations")))
        urls += [_dict(r).get("url") for r in _list(data.get("search_results"))]
        cited = _domains(urls)
    u = _dict(data.get("usage"))
    return Answer(_cap(text), _usage(u.get("prompt_tokens"), u.get("completion_tokens"), 0),
                  cited)


def parse(engine: str, data: object) -> Answer:
    data = data if isinstance(data, dict) else {}
    return {"gemini": _gemini, "anthropic": _anthropic, "openai": _openai,
            "perplexity": _perplexity}[engine](data)
