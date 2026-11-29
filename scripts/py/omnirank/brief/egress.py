"""The ONE place `omnirank brief` touches the MCP server's egress guard.

When the shared network-guard module lands, only the import below changes.
"""
from __future__ import annotations

import re

from ..mcp_server import EgressPolicy, GuardedTransport, PolicyError, _strip_controls

__all__ = ["EgressPolicy", "GuardedTransport", "PolicyError", "policy_message", "safe_text"]

# The MCP messages mention its --allow-private-network flag; brief has no such flag.
_MCP_HINT = re.compile(r"\s*\((?:--allow-private-network)[^)]*\)|"
                       r"\s*omnirank mcp egress policy:?|\s*;?\s*refused by omnirank mcp")


def safe_text(text: str, limit: int = 300) -> str:
    return _strip_controls(str(text))[:limit]


def policy_message(exc: BaseException | str) -> str:
    return safe_text(_MCP_HINT.sub("", str(exc)).strip())
