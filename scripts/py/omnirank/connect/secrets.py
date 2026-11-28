"""Secret hygiene for every connector: one ``redact()`` and the credential environment names.

``redact()`` is applied to every string that can leave the process from ``connect``:
stdout, stderr, exception messages, the action log and reports. It removes

* known token shapes (Google access tokens ``ya29.``, refresh tokens ``1//``, API keys
  ``AIza``, OAuth client secrets ``GOCSPX-``, three-part JWTs, PEM private keys);
* values that follow a secret-looking name (``Bearer x``, ``client_secret=x``,
  ``"refresh_token": "x"``, ``key=x`` ...);
* any exact value registered with ``register_secret()`` -- every credential OmniRank
  loads is registered, so an echo of it is caught even when it has no known shape.

Input is cut at ``MAX_INPUT`` characters first; every pattern's repetition is bounded by
that size and uses one character class per run (no nested quantifiers), so a hostile
multi-megabyte error body is redacted in linear time and a long secret is never cut
half-way (a shorter bound would leave the tail of a long token visible).
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from collections.abc import Mapping

MASK = "[REDACTED]"
MAX_INPUT = 1_000_000          # longer text is cut (with a marker) before redaction
MIN_REGISTERED = 8             # shorter values are too likely to be ordinary text

# Names whose value is a secret, wherever they appear (query string, form, JSON, header).
SECRET_NAMES = (
    "client_secret", "refresh_token", "access_token", "id_token", "code_verifier", "code",
    "assertion", "private_key", "private_key_id", "api_key", "apikey", "key", "password",
    "token", "device_code", "x-goog-api-key", "authorization", "proxy-authorization",
    "cookie", "set-cookie",
)
_N = "{1,1000000}"                # every run is bounded by MAX_INPUT
_NAMES = "|".join(sorted((re.escape(n) for n in SECRET_NAMES), key=len, reverse=True))

_PATTERNS = (
    # PEM blocks first (also old-style encrypted keys whose headers contain '-').
    re.compile(r"-----BEGIN [A-Z ]{0,40}PRIVATE KEY-----(?:[^-]|-(?!----END)){0,1000000}"
               r"(?:-----END [A-Z ]{0,40}PRIVATE KEY-----)?"),
    # Authorization / Proxy-Authorization / Cookie headers: any scheme, rest of the line.
    re.compile(r"(?im)((?:proxy-authorization|authorization|set-cookie|cookie)\s{0,3}[:=]"
               r"\s{0,3})(?!\[REDACTED\])[^\r\n\"']" + _N),
    re.compile(r"(?i)(\bbearer\s{1,10})[A-Za-z0-9._~+/=\-]" + _N),
    # JSON: "name": "value"  (value may contain escaped characters)
    re.compile(r'(?i)("(?:' + _NAMES + r')"\s{0,10}:\s{0,10}")(?:[^"\\]|\\.)' + _N + r'("?)'),
    # JSON escaped inside a string: \"name\": \"value\"
    re.compile(r'(?i)(\\"(?:' + _NAMES + r')\\"\s{0,10}:\s{0,10}\\")(?:[^"\\]|\\(?!"))' + _N),
    # Python repr: 'name': 'value'
    re.compile(r"(?i)('(?:" + _NAMES + r")'\s{0,10}:\s{0,10}')(?:[^'\\]|\\.)" + _N + r"('?)"),
    # URL-encoded: name%3Dvalue, %22name%22%3A%22value
    re.compile(r"(?i)(?:(?<=%22)|(?<![A-Za-z0-9_]))((?:" + _NAMES + r")(?:%3D|%22%3A%22|%22%3A%20%22|%3A))"
               r"[^&\s\"'%]" + _N),
    # form / query / header: name=value  or  name: value
    re.compile(r"(?i)(?<![A-Za-z0-9_])((?:" + _NAMES + r")\s{0,3}[=:]\s{0,3})"
               r"(?!\s|\[REDACTED\])[^\s&\"',;}{)\]]" + _N),
    re.compile(r"ya29\.[A-Za-z0-9_\-.]{10,1000000}"),
    re.compile(r"1//[A-Za-z0-9_\-]{10,1000000}"),
    re.compile(r"AIza[0-9A-Za-z_\-]{30,60}"),
    re.compile(r"GOCSPX-[A-Za-z0-9_\-]{10,200}"),
    re.compile(r"eyJ[A-Za-z0-9_\-]{5,1000000}\.[A-Za-z0-9_\-]{5,1000000}\.[A-Za-z0-9_\-]{0,1000000}"),
)

_registered: set[str] = set()


def register_secret(value: str | None) -> None:
    """Remember a loaded credential so any later echo of it is redacted."""
    if isinstance(value, str) and len(value) >= MIN_REGISTERED:
        _registered.add(value)


def is_registered(value: str) -> bool:
    return value in _registered


def forget_secrets() -> None:
    _registered.clear()


def _sub(match: re.Match) -> str:
    groups = match.groups()
    if not groups:
        return MASK
    prefix = groups[0] or ""
    suffix = groups[1] if len(groups) > 1 and groups[1] else ""
    return f"{prefix}{MASK}{suffix}"


def redact(value: object) -> str:
    text = value if isinstance(value, str) else str(value)
    if len(text) > MAX_INPUT:
        text = text[:MAX_INPUT] + " …[truncated]"
    for secret in sorted(_registered, key=len, reverse=True):
        if secret in text:
            text = text.replace(secret, MASK)
    for pattern in _PATTERNS:
        text = pattern.sub(_sub, text)
    return text


def redact_obj(value: object) -> object:
    """A deep copy of a JSON-like value with secret-named keys masked and strings redacted."""
    if isinstance(value, Mapping):
        out = {}
        for k, v in value.items():
            if isinstance(k, str) and k.lower() in SECRET_NAMES:
                out[k] = MASK
            else:
                out[k] = redact_obj(v)
        return out
    if isinstance(value, list | tuple):
        return [redact_obj(v) for v in value]
    if isinstance(value, str):
        return redact(value)
    return value


# --- credential sources (names only; values are never printed) ---------------------------

ENV_ACCESS_TOKEN = "OMNIRANK_GOOGLE_ACCESS_TOKEN"
ENV_APPLICATION_CREDENTIALS = "GOOGLE_APPLICATION_CREDENTIALS"
ENV_OAUTH_CLIENT = "OMNIRANK_GOOGLE_OAUTH_CLIENT"
ENV_CONFIG_DIR = "OMNIRANK_CONFIG_DIR"
ENV_USE_KEYCHAIN = "OMNIRANK_USE_KEYCHAIN"

KEYCHAIN_SERVICE = "omnirank"
KEYCHAIN_ACCOUNT_GOOGLE_REFRESH = "google-refresh-token"


def env_secret(name: str) -> str | None:
    value = os.environ.get(name, "").strip()
    if not value:
        return None
    register_secret(value)
    return value


def keychain_enabled() -> bool:
    return os.environ.get(ENV_USE_KEYCHAIN, "").strip() == "1"


def keychain_tool() -> str | None:
    """`security` (macOS) or `secret-tool` (Linux libsecret), if installed."""
    for tool in ("security", "secret-tool"):
        if shutil.which(tool):
            return tool
    return None


def keychain_get(service: str, account: str, *, runner=subprocess.run) -> str | None:
    """Read one secret from the OS keychain. Opt-in (OMNIRANK_USE_KEYCHAIN=1), never required.

    OmniRank never WRITES to the keychain: `security add-generic-password -w VALUE` would put
    the secret on a command line other processes can read. docs/connect/README.md shows how
    to store it yourself with an interactive prompt.
    """
    if not keychain_enabled():
        return None
    tool = keychain_tool()
    if tool == "security":
        cmd = ["security", "find-generic-password", "-s", service, "-a", account, "-w"]
    elif tool == "secret-tool":
        cmd = ["secret-tool", "lookup", "service", service, "account", account]
    else:
        return None
    try:
        done = runner(cmd, capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    value = (done.stdout or "").strip()
    if not value:
        return None
    register_secret(value)
    return value


def scrub_registered(text: str) -> str:
    """Remove only exact registered credential values. Used for DATA output (search queries,
    URLs) where pattern-based redaction could silently alter a real value; messages, logs and
    errors always go through the full ``redact()``."""
    for secret in sorted(_registered, key=len, reverse=True):
        if secret in text:
            text = text.replace(secret, MASK)
    return text
