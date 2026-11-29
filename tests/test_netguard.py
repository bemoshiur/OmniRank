"""omnirank.netguard: the shared SSRF / egress layer (used by `omnirank mcp` and the public
scanner). No network: respx answers at the httpcore layer and DNS is an injected resolver.
"""
import gzip
import ipaddress
import time

import httpcore
import httpx
import pytest
import respx
from omnirank import netguard as N

PUBLIC_IP = "93.184.215.14"


def fake_resolver(table=None):
    table = {"example.com": [PUBLIC_IP], **(table or {})}

    def resolve(host):
        host = host.lower().rstrip(".")
        if host not in table:
            raise OSError(f"cannot resolve {host}")
        return list(table[host])
    return resolve


# --- URL parsing and address policy --------------------------------------------------------------

@pytest.mark.parametrize("url,reason", [
    ("ftp://example.com/", "absolute http"),
    ("https://user:pw@example.com/", "userinfo"),
    ("https://example.com\\@evil/", "backslash"),
    ("https://exa mple.com/", "whitespace"),
    ("http://2130706433/", "non-canonical numeric"),
    ("http://0x7f.0.0.1/", "non-canonical numeric"),
    ("http://017700000001/", "non-canonical numeric"),
    ("http://127.1/", "non-canonical numeric"),
    ("https://example.com:0/", "port"),
    ("https://[1::2::3]/", "IPv6"),
    ("https://-bad-.example/", "domain name"),
    ("https://" + "a" * 2050, "1..2048"),
])
def test_parse_url_refuses(url, reason):
    with pytest.raises(N.PolicyError, match=reason):
        N.parse_url(url)


def test_parse_url_normalises_host():
    p = N.parse_url("https://EXAMPLE.com./x")
    assert (p.scheme, p.host, p.port, p.ip) == ("https", "example.com", None, None)
    assert N.parse_url("http://[::1]:8080/").host == "::1"
    assert N.parse_url("https://বাংলা.example/").host.startswith("xn--")


def test_parse_url_error_class_is_injectable():
    class Mine(N.PolicyError):
        pass
    with pytest.raises(Mine):
        N.parse_url("ftp://x/", error=Mine)


def test_ip_blocked_table():
    for bad in ("127.0.0.1", "10.1.1.1", "169.254.169.254", "::1", "fd00::1", "fe80::1",
                "::ffff:10.0.0.1", "64:ff9b::7f00:1", "2002:7f00:1::", "2001::1", "0.0.0.0",
                "100.64.0.1", "192.168.1.1", "172.16.0.1", "224.0.0.1", "255.255.255.255"):
        assert N.ip_blocked(ipaddress.ip_address(bad)), bad
    for good in (PUBLIC_IP, "8.8.8.8", "2606:4700:4700::1111", "::ffff:8.8.8.8"):
        assert not N.ip_blocked(ipaddress.ip_address(good)), good


@pytest.mark.parametrize("url", ["http://localhost/", "http://a.localhost/", "http://x.internal/",
                                 "http://printer.local/", "http://r.home.arpa/",
                                 "http://127.0.0.1/", "http://[::1]/",
                                 "http://169.254.169.254/latest/meta-data/"])
def test_policy_refuses_local_targets_without_an_override_hint(url):
    policy = N.EgressPolicy(resolver=fake_resolver({"localhost": ["127.0.0.1"]}))
    with pytest.raises(N.PolicyError) as exc:
        policy.check_url(url)
    assert "--allow-private-network" not in str(exc.value)


def test_policy_one_message_for_private_and_unresolvable_names():
    policy = N.EgressPolicy(resolver=fake_resolver({"rebind.example": ["10.0.0.1"],
                                                    "mixed.example": [PUBLIC_IP, "127.0.0.1"]}))
    msgs = []
    for host in ("rebind.example", "mixed.example", "nx.example"):
        with pytest.raises(N.PolicyError) as exc:
            policy.check_url(f"https://{host}/")
        msgs.append(str(exc.value).replace(host, "H"))
    assert len(set(msgs)) == 1 and "10.0.0.1" not in msgs[0]


def test_policy_allows_public_and_allow_private_override():
    assert N.EgressPolicy(resolver=fake_resolver()).addresses("example.com") == [PUBLIC_IP]
    loose = N.EgressPolicy(allow_private=True, resolver=fake_resolver({"localhost":
                                                                        ["127.0.0.1"]}))
    assert loose.addresses("localhost") == ["127.0.0.1"]


# --- connect time (DNS pinning) -------------------------------------------------------------------

def test_backend_dials_the_checked_ip(monkeypatch):
    seen = []
    monkeypatch.setattr("httpcore.SyncBackend.connect_tcp",
                        lambda self, host, port, **kw: seen.append((host, port)) or "s")
    backend = N.GuardedBackend(N.EgressPolicy(resolver=fake_resolver()))
    assert backend.connect_tcp("example.com", 443) == "s"
    assert seen == [(PUBLIC_IP, 443)]


def test_backend_refuses_a_rebound_name():
    backend = N.GuardedBackend(N.EgressPolicy(resolver=fake_resolver({"example.com":
                                                                       ["10.0.0.7"]})))
    with pytest.raises(httpcore.ConnectError) as exc:
        backend.connect_tcp("example.com", 443)
    assert "10.0.0.7" not in str(exc.value)


def test_transport_installs_backend_and_fails_closed(monkeypatch):
    t = N.GuardedTransport(N.EgressPolicy(resolver=fake_resolver()))
    assert isinstance(t._inner._pool._network_backend, N.GuardedBackend)
    t.close()

    class NoPool(httpx.BaseTransport):
        pass
    monkeypatch.setattr(httpx, "HTTPTransport", NoPool)
    with pytest.raises(RuntimeError, match="connect-time"):
        N.GuardedTransport(N.EgressPolicy(resolver=fake_resolver()))


def _client(policy=None, **kw):
    t = N.GuardedTransport(policy or N.EgressPolicy(resolver=fake_resolver()), **kw)
    return httpx.Client(transport=t, follow_redirects=False)


def test_transport_checks_every_request_url():
    with respx.mock(assert_all_called=False) as rx, _client() as c:
        meta = rx.get("http://169.254.169.254/").mock(return_value=httpx.Response(200))
        with pytest.raises(httpx.ConnectError, match="egress"):
            c.get("http://169.254.169.254/")
    assert not meta.called


# --- decompression bombs: limits are on DECODED bytes ------------------------------------------

def _raw(body, enc):
    return httpx.Response(200, stream=httpx.ByteStream(body), headers={"Content-Encoding": enc})


def test_requests_offer_only_stdlib_countable_encodings():
    with respx.mock() as rx, _client() as c:
        route = rx.get("https://example.com/").mock(return_value=httpx.Response(200, text="ok"))
        c.get("https://example.com/", headers={"Accept-Encoding": "br, zstd, gzip"})
    assert route.calls.last.request.headers["accept-encoding"] == "gzip, deflate"


def test_gzip_bomb_is_refused_on_decoded_size():
    bomb = gzip.compress(b"\0" * (4 << 20))          # 4 MiB decoded, ~4 KiB on the wire
    policy = N.EgressPolicy(resolver=fake_resolver(), max_response_bytes=1 << 20)
    assert len(bomb) < policy.max_response_bytes
    with respx.mock() as rx, _client(policy) as c:
        rx.get("https://example.com/").mock(return_value=_raw(bomb, "gzip"))
        with pytest.raises(httpx.ReadError, match="decoded"):
            c.get("https://example.com/")


def test_deflate_bomb_is_refused_on_decoded_size():
    import zlib
    policy = N.EgressPolicy(resolver=fake_resolver(), max_response_bytes=1 << 20)
    raw = zlib.compressobj(wbits=-15)
    raw = raw.compress(b"\0" * (4 << 20)) + raw.flush()
    for body in (zlib.compress(b"\0" * (4 << 20)), raw):
        with respx.mock() as rx, _client(policy) as c:
            rx.get("https://example.com/").mock(return_value=_raw(body, "deflate"))
            with pytest.raises(httpx.ReadError, match="decoded"):
                c.get("https://example.com/")


def test_decoded_bytes_count_toward_the_shared_budget():
    budget = N.Budget(max_requests=10, max_total_bytes=50_000, seconds=10)
    body = gzip.compress(b"a" * 60_000)
    with respx.mock() as rx, _client(budget=budget) as c:
        rx.get("https://example.com/").mock(return_value=_raw(body, "gzip"))
        with pytest.raises(httpx.ReadError, match="byte budget"):
            c.get("https://example.com/")


def test_small_compressed_bodies_are_decoded_normally():
    import zlib
    raw_deflate = zlib.compressobj(wbits=-15)
    raw_deflate = raw_deflate.compress(b"hello") + raw_deflate.flush()
    for enc, body in (("gzip", gzip.compress(b"hello")),
                      ("deflate", zlib.compress(b"hello")), ("deflate", raw_deflate),
                      ("GZIP", gzip.compress(b"hello"))):
        with respx.mock() as rx, _client() as c:
            rx.get("https://example.com/").mock(return_value=_raw(body, enc))
            resp = c.get("https://example.com/")
        assert resp.content == b"hello", enc
        assert resp.headers["content-encoding"] == enc, "gates still see the real encoding"


def test_exactly_the_limit_decoded_is_accepted():
    policy = N.EgressPolicy(resolver=fake_resolver(), max_response_bytes=100_000)
    with respx.mock() as rx, _client(policy) as c:
        rx.get("https://example.com/").mock(return_value=_raw(gzip.compress(b"z" * 100_000),
                                                               "gzip"))
        assert len(c.get("https://example.com/").content) == 100_000


@pytest.mark.parametrize("enc", ["br", "zstd", "gzip, gzip", "gzip, br", "x-custom",
                                 "compress"])
def test_encodings_that_cannot_be_counted_are_refused(enc):
    # bodies respx can itself read back (it reads mocked responses with httpx decoders)
    body = {"gzip, gzip": gzip.compress(gzip.compress(b"abc")),
            "gzip, br": gzip.compress(b"abc")}.get(enc, b"abc")
    with respx.mock() as rx, _client() as c:
        rx.get("https://example.com/").mock(return_value=_raw(body, enc))
        with pytest.raises(httpx.ReadError, match="Content-Encoding"):
            c.get("https://example.com/")


def test_corrupt_compressed_body_is_an_error():
    with respx.mock() as rx, _client() as c:
        rx.get("https://example.com/").mock(return_value=_raw(b"not gzip at all", "gzip"))
        with pytest.raises(httpx.HTTPError):
            c.get("https://example.com/")


def test_identity_content_encoding_is_accepted():
    with respx.mock() as rx, _client() as c:
        rx.get("https://example.com/").mock(return_value=httpx.Response(
            200, content=b"abc", headers={"Content-Encoding": "identity"}))
        assert c.get("https://example.com/").content == b"abc"


def test_byte_budget_counts_the_body():
    policy = N.EgressPolicy(resolver=fake_resolver(), max_response_bytes=10)
    with respx.mock() as rx, _client(policy) as c:
        rx.get("https://example.com/").mock(return_value=httpx.Response(200, content=b"x" * 11))
        with pytest.raises(httpx.ReadError, match="larger than 10 bytes"):
            c.get("https://example.com/")
        rx.get("https://example.com/ok").mock(return_value=httpx.Response(200, content=b"x" * 10))
        assert c.get("https://example.com/ok").content == b"x" * 10


def test_cancel_provider_stops_requests():
    import threading
    ev = threading.Event()
    ev.set()
    with respx.mock(assert_all_called=False) as rx, _client(cancel=lambda: ev) as c:
        rx.get("https://example.com/").mock(return_value=httpx.Response(200))
        with pytest.raises(httpx.ConnectError, match="cancelled"):
            c.get("https://example.com/")


# --- shared budgets (scanner) ---------------------------------------------------------------------

class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_budget_request_count():
    budget = N.Budget(max_requests=2, max_total_bytes=1000, seconds=10)
    with respx.mock() as rx, _client(budget=budget) as c:
        rx.get("https://example.com/").mock(return_value=httpx.Response(200, text="ok"))
        c.get("https://example.com/")
        c.get("https://example.com/")
        with pytest.raises(httpx.ConnectError, match="request budget"):
            c.get("https://example.com/")
    assert budget.exhausted


def test_budget_total_bytes_across_requests():
    budget = N.Budget(max_requests=10, max_total_bytes=15, seconds=10)
    with respx.mock() as rx, _client(budget=budget) as c:
        rx.get("https://example.com/").mock(return_value=httpx.Response(200, content=b"x" * 10))
        c.get("https://example.com/")
        with pytest.raises(httpx.ReadError, match="byte budget"):
            c.get("https://example.com/")
    assert budget.exhausted and budget.bytes_read <= 15


def test_budget_deadline_uses_injected_clock():
    clock = Clock()
    budget = N.Budget(max_requests=10, max_total_bytes=1000, seconds=5, clock=clock)
    with respx.mock() as rx, _client(budget=budget) as c:
        rx.get("https://example.com/").mock(return_value=httpx.Response(200, text="ok"))
        c.get("https://example.com/")
        clock.t += 6
        with pytest.raises(httpx.ConnectError, match="time budget"):
            c.get("https://example.com/")


def test_per_request_deadline_cuts_a_drip():
    class Drip(httpx.SyncByteStream):
        def __iter__(self):
            for _ in range(50):
                time.sleep(0.05)
                yield b"x"
    policy = N.EgressPolicy(resolver=fake_resolver(), fetch_deadline=0.2)
    with respx.mock() as rx, _client(policy) as c:
        rx.get("https://example.com/").mock(side_effect=lambda r: httpx.Response(200,
                                                                                 stream=Drip()))
        started = time.monotonic()
        with pytest.raises(httpx.ReadError, match="deadline"):
            c.get("https://example.com/")
    assert time.monotonic() - started < 2


# --- scan finding: Content-Length: 0 is not proof that there is no body ----------------------

def _fake_response(status=200, headers=None):
    return httpx.Response(status, headers=headers or {}, request=httpx.Request("GET", "https://a.example/"))


def test_content_length_zero_alone_is_bodiless():
    from omnirank import netguard
    assert netguard._bodiless(httpx.Request("GET", "https://a.example/"),
                              _fake_response(headers={"Content-Length": "0"}))


def test_content_length_zero_with_transfer_encoding_is_not_bodiless():
    from omnirank import netguard
    resp = _fake_response(headers={"Content-Length": "0", "Transfer-Encoding": "chunked"})
    assert not netguard._bodiless(httpx.Request("GET", "https://a.example/"), resp)


def test_repeated_content_length_headers_are_not_bodiless():
    from omnirank import netguard
    resp = httpx.Response(200, headers=[("Content-Length", "0"), ("Content-Length", "5")],
                          request=httpx.Request("GET", "https://a.example/"))
    assert not netguard._bodiless(httpx.Request("GET", "https://a.example/"), resp)


def test_head_204_304_and_1xx_stay_bodiless():
    from omnirank import netguard
    for status in (204, 304, 101):
        assert netguard._bodiless(httpx.Request("GET", "https://a.example/"),
                                  _fake_response(status))
    assert netguard._bodiless(httpx.Request("HEAD", "https://a.example/"), _fake_response())


# --- the fetch deadline covers the wait for headers, not just the body ---------------------------

class _NoChunks(httpx.SyncByteStream):
    def __iter__(self):
        return iter(())


class _SlowHeaders(httpx.BaseTransport):
    """Stands in for a server slow to send headers: it honours the read timeout the
    request carries (as httpcore does) and otherwise waits `delay` seconds."""

    def __init__(self, delay=4.0, status=200, on_call=None):
        self.delay, self.status, self.on_call, self.seen = delay, status, on_call, []

    def handle_request(self, request):
        timeout = request.extensions.get("timeout", {})
        self.seen.append(dict(timeout))
        if self.on_call is not None:
            self.on_call()
        read = timeout.get("read")
        if read is not None and read < self.delay:
            time.sleep(read)
            raise httpx.ReadTimeout("timed out", request=request)
        time.sleep(self.delay)
        return httpx.Response(self.status, stream=_NoChunks(), request=request)


def _guarded(inner, deadline, cancel=None):
    policy = N.EgressPolicy(allow_private=True, fetch_deadline=deadline)
    transport = N.GuardedTransport(policy, cancel=cancel)
    transport._inner = inner
    return transport


def test_slow_headers_are_cut_at_the_fetch_deadline():
    inner = _SlowHeaders(delay=4.0)
    started = time.monotonic()
    with httpx.Client(transport=_guarded(inner, 0.3)) as c, \
            pytest.raises(httpx.TransportError, match="deadline"):
        c.get("http://127.0.0.1/")
    assert time.monotonic() - started < 2
    assert all(0 < inner.seen[0][k] <= 0.3 for k in ("connect", "read", "write", "pool"))


@pytest.mark.parametrize("status", [200, 204])
def test_deadline_is_checked_when_headers_arrive_even_without_a_body(status):
    class Late(_SlowHeaders):
        def handle_request(self, request):        # ignores the timeout: arrives late
            time.sleep(0.3)
            return httpx.Response(status, stream=_NoChunks(), request=request)
    with httpx.Client(transport=_guarded(Late(), 0.1)) as c, \
            pytest.raises(httpx.TransportError, match="deadline"):
        c.get("http://127.0.0.1/")


def test_cancel_during_the_header_wait_is_honoured():
    import threading
    ev = threading.Event()
    inner = _SlowHeaders(delay=0.0, status=204, on_call=ev.set)
    with httpx.Client(transport=_guarded(inner, 5, cancel=lambda: ev)) as c, \
            pytest.raises(httpx.TransportError, match="cancelled"):
        c.get("http://127.0.0.1/")
