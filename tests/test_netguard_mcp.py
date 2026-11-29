"""`omnirank mcp` uses the shared netguard layer: same objects, same messages, and the
decompression-bomb fix (limits on DECODED bytes) reaches the MCP fetch path."""
import gzip

import httpx
import respx
from omnirank import mcp_server as M
from omnirank import netguard as N

from tests.test_mcp_server import call, fake_resolver, ready, root, server, tool_error  # noqa: F401


def test_mcp_reuses_the_shared_layer():
    assert M.ip_blocked is N.ip_blocked
    assert M.BLOCKED_NETWORKS is N.BLOCKED_NETWORKS
    assert issubclass(M.EgressPolicy, N.EgressPolicy)
    assert issubclass(M.GuardedTransport, N.GuardedTransport)
    assert issubclass(M.GuardedBackend, N.GuardedBackend)
    assert issubclass(M.PolicyError, M.ArgumentError)
    assert issubclass(M.PolicyError, N.PolicyError)


def test_mcp_keeps_its_override_hint():
    policy = M.EgressPolicy(resolver=fake_resolver())
    try:
        policy.check_url("http://127.0.0.1/")
    except M.PolicyError as exc:
        assert "--allow-private-network" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("loopback must be refused")


def test_mcp_refuses_a_gzip_bomb(server):  # noqa: F811
    ready(server)
    bomb = gzip.compress(b"<html>" + b" " * (8 << 20))
    with respx.mock(assert_all_called=True) as rx:
        route = rx.get("https://example.com/bomb").mock(return_value=httpx.Response(
            200, stream=httpx.ByteStream(bomb), headers={"Content-Encoding": "gzip"}))
        err = tool_error(call(server, "schema_validate", {"url": "https://example.com/bomb"}))
    assert "decoded" in err
    assert route.calls.last.request.headers["accept-encoding"] == "gzip, deflate"
