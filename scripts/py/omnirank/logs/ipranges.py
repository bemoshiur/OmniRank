"""OPTIONAL check of a crawler's user-agent claim against IP ranges the operator publishes.

OmniRank does not download any ranges (no network): you save the operator's published file
and pass it with ``--ip-ranges``. Two shapes:

* ``TOKEN=FILE`` -- ranges for one crawler. FILE is a JSON list of CIDR strings, a JSON
  object with a ``prefixes`` list of ``{"ipv4Prefix": ...}`` / ``{"ipv6Prefix": ...}``
  entries (the shape some operators publish), or text with one CIDR per line (``#``
  comments allowed).
* ``FILE`` -- ranges for several crawlers: a JSON object ``{"GPTBot": ["CIDR", ...], ...}``
  or text lines ``TOKEN CIDR``.

Tokens must be crawlers the taxonomy knows (case-insensitive). Reverse-DNS verification is
NOT built. Results per hit: ``verified`` (the IP is inside the ranges given for that
crawler), ``mismatch`` (ranges were given and the IP is outside them: likely spoofed),
``unverifiable`` (ranges were given but the log has no usable IP) and ``not_checked`` (no
ranges given for that crawler).
"""
from __future__ import annotations

import ipaddress
import json
from pathlib import Path

from . import bots
from .paths import PathError, confined

MAX_RANGES_BYTES = 1024 * 1024
MAX_NETWORKS = 100_000
_Network = ipaddress.IPv4Network | ipaddress.IPv6Network


class RangesError(Exception):
    pass


def _network(raw: object, where: str) -> _Network:
    if not isinstance(raw, str) or len(raw) > 64:
        raise RangesError(f"{where}: {str(raw)[:40]!r} is not a CIDR range")
    try:
        return ipaddress.ip_network(raw.strip(), strict=False)
    except ValueError:
        raise RangesError(f"{where}: {raw[:40]!r} is not a CIDR range") from None


class IpRanges:
    def __init__(self) -> None:
        self._nets: dict[str, list[_Network]] = {}
        self._count = 0

    def _token(self, raw: str, where: str) -> str:
        known = {b.token.lower(): b.token for b in bots.taxonomy()}
        token = known.get(raw.strip().lower())
        if token is None:
            raise RangesError(f"{where}: {raw[:40]!r} is not a known AI crawler token "
                              f"({', '.join(sorted(known.values()))})")
        return token

    def _add(self, token: str, net: _Network, where: str) -> None:
        self._count += 1
        if self._count > MAX_NETWORKS:
            raise RangesError(f"{where}: more than {MAX_NETWORKS} ranges")
        self._nets.setdefault(token, []).append(net)

    def load(self, spec: str, *, root: Path) -> None:
        token = None
        path_text = spec
        if "=" in spec:
            token_text, path_text = spec.split("=", 1)
            token = self._token(token_text, spec[:80])
        try:
            path = confined(path_text, root)
            if path.stat().st_size > MAX_RANGES_BYTES:
                raise RangesError(f"{path_text}: larger than {MAX_RANGES_BYTES} bytes")
            text = path.read_text(encoding="utf-8")
        except PathError as exc:
            raise RangesError(str(exc)) from None
        except OSError as exc:
            raise RangesError(f"cannot read {path_text}: {exc.strerror or exc}") from None
        except UnicodeDecodeError:
            raise RangesError(f"{path_text} is not UTF-8 text") from None
        stripped = text.lstrip()
        if stripped.startswith(("[", "{")):
            try:
                data = json.loads(text)
            except (ValueError, RecursionError):
                raise RangesError(f"{path_text} is not valid JSON") from None
            self._load_json(data, token, path_text)
        else:
            self._load_text(text, token, path_text)
        if not self._nets:
            raise RangesError(f"{path_text}: no ranges found")

    def _load_json(self, data: object, token: str | None, where: str) -> None:
        if token is not None:
            if isinstance(data, dict) and isinstance(data.get("prefixes"), list):
                items = []
                for p in data["prefixes"]:
                    value = (p.get("ipv4Prefix") or p.get("ipv6Prefix")
                             if isinstance(p, dict) else None)
                    items.append(value)
            elif isinstance(data, list):
                items = data
            else:
                raise RangesError(f"{where}: expected a list of CIDR ranges or a 'prefixes' "
                                  "list")
            for item in items:
                self._add(token, _network(item, where), where)
            return
        if not isinstance(data, dict):
            raise RangesError(f"{where}: expected an object mapping crawler tokens to ranges "
                              "(or use TOKEN=FILE)")
        for raw_token, nets in data.items():
            tok = self._token(str(raw_token), where)
            if not isinstance(nets, list):
                raise RangesError(f"{where}: the ranges for {tok} must be a list")
            for item in nets:
                self._add(tok, _network(item, where), where)

    def _load_text(self, text: str, token: str | None, where: str) -> None:
        for n, line in enumerate(text.splitlines(), 1):
            line = line.split("#", 1)[0].strip()
            if not line:
                continue
            at = f"{where} line {n}"
            if token is not None:
                self._add(token, _network(line, at), at)
                continue
            parts = line.split()
            if len(parts) != 2:
                raise RangesError(f"{at}: expected 'TOKEN CIDR' (or use TOKEN=FILE)")
            self._add(self._token(parts[0], at), _network(parts[1], at), at)

    def tokens(self) -> list[str]:
        return sorted(self._nets)

    def check(self, token: str, ip: str | None) -> str:
        nets = self._nets.get(token)
        if not nets:
            return "not_checked"
        try:
            addr = ipaddress.ip_address((ip or "").strip())
        except ValueError:
            return "unverifiable"
        return "verified" if any(addr in n for n in nets) else "mismatch"
