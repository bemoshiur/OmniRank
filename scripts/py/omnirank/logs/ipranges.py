"""OPTIONAL check of a crawler's user-agent claim against IP ranges the operator publishes.

OmniRank does not download any ranges (no network): you save the operator's published file
and pass it with ``--ip-ranges``. Two shapes:

* ``TOKEN=FILE`` -- ranges for one crawler. FILE is a JSON list of CIDR strings, a JSON
  object with a ``prefixes`` list of ``{"ipv4Prefix": ...}`` / ``{"ipv6Prefix": ...}``
  entries (the shape some operators publish), or text with one CIDR per line (``#``
  comments allowed).
* ``FILE`` -- ranges for several crawlers: a JSON object ``{"GPTBot": ["CIDR", ...], ...}``
  or text lines ``TOKEN CIDR``.

Tokens must be crawlers the taxonomy knows (case-insensitive). A range that matches every
address (``0.0.0.0/0``, ``::/0``, ``::ffff:0.0.0.0/96``) is refused, and every file must
contain at least one range. IPv4-mapped IPv6 addresses and ranges (``::ffff:a.b.c.d``) are
compared as IPv4. Ranges are merged and indexed (binary search), so a check costs
O(log n) however many ranges are loaded. Reverse-DNS verification is NOT built. Results per hit: ``verified`` (the IP is inside the ranges given for that
crawler), ``mismatch`` (ranges were given and the IP is outside them: likely spoofed),
``unverifiable`` (ranges were given but the log has no usable IP) and ``not_checked`` (no
ranges given for that crawler).
"""
from __future__ import annotations

import bisect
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
        net = ipaddress.ip_network(raw.strip(), strict=False)
    except ValueError:
        raise RangesError(f"{where}: {raw[:40]!r} is not a CIDR range") from None
    if net.version == 6 and net.prefixlen >= 96 and net.network_address.ipv4_mapped:
        mapped = net.network_address.ipv4_mapped
        net = ipaddress.ip_network(f"{mapped}/{net.prefixlen - 96}", strict=False)
    if net.prefixlen == 0:
        raise RangesError(f"{where}: {raw[:40]!r} matches every address; refused")
    return net


def _address(raw: str | None) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        addr = ipaddress.ip_address((raw or "").strip())
    except ValueError:
        return None
    if addr.version == 6 and addr.ipv4_mapped is not None:
        return addr.ipv4_mapped
    return addr


class IpRanges:
    def __init__(self) -> None:
        self._nets: dict[str, list[_Network]] = {}
        self._count = 0
        self._known = {b.token.lower(): b.token for b in bots.taxonomy()}
        # token -> version -> (sorted merged starts, matching ends), built on first check
        self._index: dict[str, dict[int, tuple[list[int], list[int]]]] = {}

    def _token(self, raw: str, where: str) -> str:
        token = self._known.get(raw.strip().lower())
        if token is None:
            raise RangesError(f"{where}: {raw[:40]!r} is not a known AI crawler token "
                              f"({', '.join(sorted(self._known.values()))})")
        return token

    def _add(self, token: str, net: _Network, where: str) -> None:
        self._count += 1
        if self._count > MAX_NETWORKS:
            raise RangesError(f"{where}: more than {MAX_NETWORKS} ranges")
        self._nets.setdefault(token, []).append(net)
        self._index.pop(token, None)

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
        before = self._count
        stripped = text.lstrip()
        if stripped.startswith(("[", "{")):
            try:
                data = json.loads(text)
            except (ValueError, RecursionError):
                raise RangesError(f"{path_text} is not valid JSON") from None
            self._load_json(data, token, path_text)
        else:
            self._load_text(text, token, path_text)
        if self._count == before:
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

    def _build(self, token: str) -> dict[int, tuple[list[int], list[int]]]:
        by_version: dict[int, list[tuple[int, int]]] = {}
        for n in self._nets[token]:
            by_version.setdefault(n.version, []).append(
                (int(n.network_address), int(n.broadcast_address)))
        index = {}
        for version, spans in by_version.items():
            spans.sort()
            starts: list[int] = []
            ends: list[int] = []
            for lo, hi in spans:
                if ends and lo <= ends[-1] + 1:
                    ends[-1] = max(ends[-1], hi)
                else:
                    starts.append(lo)
                    ends.append(hi)
            index[version] = (starts, ends)
        self._index[token] = index
        return index

    def check(self, token: str, ip: str | None) -> str:
        if not self._nets.get(token):
            return "not_checked"
        addr = _address(ip)
        if addr is None:
            return "unverifiable"
        index = self._index.get(token) or self._build(token)
        starts, ends = index.get(addr.version, ([], []))
        value = int(addr)
        i = bisect.bisect_right(starts, value) - 1
        return "verified" if i >= 0 and value <= ends[i] else "mismatch"
