"""Review fixes for the public scanner (IDN hosts, slow-loris, IPv6 /64 rate keys, scan
wall-clock deadline, bodiless responses, Unicode numeric hosts, explicit IPv6 guards)."""
import ipaddress
import re
import socket
import threading
import time
from urllib.parse import quote

import httpx
import pytest
import respx
from omnirank import netguard as N
from omnirank.scanner import cli as scli
from omnirank.scanner import engine as E
from omnirank.scanner import limits as L
from omnirank.scanner import server as srv

from tests.test_scanner import (
    PAGE,
    PUBLIC_IP,
    Clock,
    get,
    resolver,
    scan,
    service,
    site,
)

# --- (1) IDN sites are scanned, not refused as "other host" --------------------------------------

MUNCHEN = "xn--mnchen-3ya.de"
BN_HOST = "উদাহরণ.বাংলা".encode("idna").decode("ascii")


@pytest.mark.parametrize("url,host", [
    ("https://münchen.de/", MUNCHEN),
    ("https://MÜNCHEN.DE/", MUNCHEN),
    ("https://münchen.de./", MUNCHEN),
    (f"https://{MUNCHEN}/", MUNCHEN),
    ("https://উদাহরণ.বাংলা/", BN_HOST),
])
def test_idn_sites_are_scanned(url, host):
    svc = service(resolver=resolver({host: [PUBLIC_IP]}))
    with respx.mock(assert_all_called=False) as rx:
        routes = site(rx, host=host)
        # respx's host= matcher compares the Unicode host; match the punycode URL text
        rx.route(url__regex=rf"https?://{re.escape(host)}/.*").mock(
            return_value=httpx.Response(404, text=""))
        status, _, body = scan(svc, url)
    assert status == 200, body
    assert routes["/"].called
    assert body["site"] == f"https://{host}"
    # (the fixture page's canonical points at example.com: THAT is another host)
    assert not [n for n in body["scanner"]["notFetched"]
                if n["reason"] == "other-host" and host in n["url"]]
    assert {"url": "https://example.com/", "reason": "other-host"} in \
        body["scanner"]["notFetched"]


def test_idn_lookalike_other_host_is_still_refused():
    t = E.ScanTransport(E.ScanPolicy(resolver=resolver({MUNCHEN: [PUBLIC_IP],
                                                        "xn--mnchen-2ya.de": [PUBLIC_IP]})),
                        budget=N.Budget(max_requests=9, max_total_bytes=10**6, seconds=60),
                        target=N.parse_url("https://münchen.de/"),
                        robots=E.Robots.allow_all())
    with respx.mock(assert_all_called=False) as rx, httpx.Client(transport=t) as c:
        other = rx.route().mock(return_value=httpx.Response(200))
        with pytest.raises(httpx.ConnectError, match="other host"):
            c.get("https://mönchen.de/")
    assert not other.called


# --- M1: Unicode digits / ideographic dots are IP literals after normalisation -------------------

@pytest.mark.parametrize("url,ip", [("http://８.８.８.８/", "8.8.8.8"),
                                    ("http://127。0。0。1/", "127.0.0.1"),
                                    ("http://１０．０．０．１/", "10.0.0.1")])
def test_unicode_numeric_hosts_are_ip_literals(url, ip):
    p = N.parse_url(url)
    assert p.ip == ipaddress.ip_address(ip) and p.host == ip


@pytest.mark.parametrize("url", ["http://０x7f.1/", "http://１２７。１/"])
def test_unicode_non_canonical_numeric_hosts_refused(url):
    with pytest.raises(N.PolicyError, match="non-canonical"):
        N.parse_url(url)


def test_unicode_loopback_is_blocked_by_policy_and_scanner():
    with pytest.raises(N.PolicyError):
        N.EgressPolicy(resolver=resolver()).check_url("http://127。0。0。1/")
    status, _, body = scan(service(), "http://１２７.０.０.１/")
    assert status == 400 and body["error"]["code"] in {"invalid-url", "blocked-target"}


# --- M9: explicit IPv6 wrappers work without stdlib classification -------------------------------

@pytest.mark.parametrize("addr", ["::ffff:10.0.0.1", "64:ff9b::a00:1", "2002:a00:1::1",
                                  "2001::1", "2001:0:4136:e378:8000:63bf:3fff:fdd2"])
def test_explicit_ipv6_wrapper_guards(monkeypatch, addr):
    for name in ("is_private", "is_loopback", "is_link_local", "is_multicast", "is_reserved",
                 "is_unspecified", "is_site_local"):
        monkeypatch.setattr(ipaddress.IPv6Address, name, property(lambda self: False))
    monkeypatch.setattr(ipaddress.IPv6Address, "is_global", property(lambda self: True))
    assert N.ip_blocked(ipaddress.IPv6Address(addr))
    assert not N.ip_blocked(ipaddress.IPv6Address("2606:4700:4700::1111"))


# --- M6: bodiless responses are not refused for an un-offered encoding ----------------------------

def _client():
    return httpx.Client(transport=N.GuardedTransport(N.EgressPolicy(resolver=resolver())))


@pytest.mark.parametrize("status,headers", [(204, {}), (304, {}),
                                            (200, {"Content-Length": "0"})])
def test_bodiless_responses_with_odd_encoding_are_fine(status, headers):
    with respx.mock() as rx, _client() as c:
        rx.get("https://example.com/").mock(return_value=httpx.Response(
            status, stream=httpx.ByteStream(b""),
            headers={"Content-Encoding": "br", **headers}))
        assert c.get("https://example.com/").status_code == status


def test_head_with_odd_encoding_is_fine():
    with respx.mock() as rx, _client() as c:
        rx.head("https://example.com/").mock(return_value=httpx.Response(
            200, stream=httpx.ByteStream(b""), headers={"Content-Encoding": "br",
                                                        "Content-Length": "1234"}))
        assert c.head("https://example.com/").status_code == 200


def test_body_with_odd_encoding_is_still_refused():
    with respx.mock() as rx, _client() as c:
        rx.get("https://example.com/").mock(return_value=httpx.Response(
            200, stream=httpx.ByteStream(b"abc"), headers={"Content-Encoding": "br"}))
        with pytest.raises(httpx.ReadError, match="Content-Encoding"):
            c.get("https://example.com/")


# --- M2: whole-scan wall-clock deadline reaches in-flight reads ---------------------------------

def test_request_timeouts_are_capped_by_the_remaining_scan_budget():
    clock = Clock()
    budget = N.Budget(max_requests=9, max_total_bytes=10**6, seconds=5, clock=clock)
    t = E.ScanTransport(E.ScanPolicy(resolver=resolver()), budget=budget,
                        target=N.parse_url("https://example.com/"),
                        robots=E.Robots.allow_all())
    seen = []

    class Inner:
        def handle_request(self, request):
            seen.append(dict(request.extensions["timeout"]))
            return httpx.Response(200, stream=httpx.ByteStream(b"ok"))

        def close(self):
            pass
    t._inner = Inner()
    clock.t += 4
    with httpx.Client(transport=t, timeout=15) as c:
        c.get("https://example.com/")
    assert seen and all(v is not None and 0 < v <= 1.0 for v in seen[0].values()), seen


# --- (2) slow-loris: total deadline for the request head, per-IP connection cap ----------------

class _StubServer:
    def __init__(self, clock, deadline=10.0):
        self.service = service()
        self.clock = clock
        self.header_deadline = deadline


def _run_handler(stub, sock):
    def go():
        try:
            srv.Handler(sock, ("203.0.113.9", 1234), stub)
        except OSError:
            pass
        finally:
            sock.close()
    t = threading.Thread(target=go, daemon=True)
    t.start()
    return t


def test_request_head_must_arrive_within_the_total_deadline():
    clock = Clock()
    server_side, client = socket.socketpair()
    client.settimeout(5)
    t = _run_handler(_StubServer(clock), server_side)
    client.sendall(b"GET / HTTP/1.0\r\n")
    time.sleep(0.2)
    clock.t += 11                        # the slow client is past the head deadline
    client.sendall(b"Host: a\r\n")       # wakes the recv already waiting
    time.sleep(0.2)
    try:
        client.sendall(b"X-Slow: 1\r\n\r\n")    # the next read is past the deadline
    except OSError:
        pass                                     # already dropped: also a pass
    t.join(5)
    assert not t.is_alive()
    data = b""
    while True:
        chunk = client.recv(4096)
        if not chunk:
            break
        data += chunk
    assert b"200" not in data.split(b"\r\n", 1)[0]
    client.close()


def test_request_head_within_deadline_is_served():
    clock = Clock()
    server_side, client = socket.socketpair()
    client.settimeout(5)
    t = _run_handler(_StubServer(clock), server_side)
    client.sendall(b"GET / HTTP/1.0\r\nHost: a\r\n\r\n")
    t.join(5)
    assert client.recv(64).startswith(b"HTTP/1.0 200")
    client.close()


def test_per_ip_connection_cap(monkeypatch):
    import socketserver
    started, dropped = [], []
    monkeypatch.setattr(socketserver.ThreadingMixIn, "process_request",
                        lambda self, req, addr: started.append(addr))
    httpd = srv.ScannerHTTPServer(("127.0.0.1", 0), service(), bind_and_activate=False)
    monkeypatch.setattr(httpd, "shutdown_request", lambda req: dropped.append(req))
    try:
        for i in range(6):
            httpd.process_request(f"r{i}", ("198.51.100.1", i))
        httpd.process_request("other", ("198.51.100.2", 1))
        assert len(started) == srv.MAX_PER_IP + 1 and len(dropped) == 6 - srv.MAX_PER_IP
        httpd._release("198.51.100.1")
        httpd.process_request("again", ("198.51.100.1", 9))
        assert started[-1] == ("198.51.100.1", 9)
        # one IPv6 /64 counts as one client
        for i in range(srv.MAX_PER_IP + 1):
            httpd.process_request(f"v6{i}", (f"2001:db8:1:2::{i + 1}", 1, 0, 0))
        assert dropped[-1] == f"v6{srv.MAX_PER_IP}"
    finally:
        httpd.server_close()


# --- M7: IPv6 rate-limit keys aggregate to /64 ---------------------------------------------------

def test_client_key_aggregates_ipv6_by_64():
    assert L.client_key("2001:db8:1:2::1") == L.client_key("2001:db8:1:2:ffff::9")
    assert L.client_key("2001:db8:1:2::1") != L.client_key("2001:db8:1:3::1")
    assert L.client_key("::ffff:198.51.100.7") == "198.51.100.7"
    assert L.client_key("198.51.100.7") == "198.51.100.7"
    assert L.client_key("unknown") == "unknown"


def test_rate_limiter_treats_one_ipv6_64_as_one_client():
    rl = L.RateLimiter(per_ip_capacity=1, per_ip_refill=0.0, global_capacity=100,
                       global_refill=0.0, clock=Clock())
    assert rl.allow("2001:db8:1:2::1")[0]
    assert not rl.allow("2001:db8:1:2::abcd")[0]
    assert rl.allow("2001:db8:1:3::1")[0]


def test_service_scan_limit_per_ipv6_64():
    svc = service(scan_rate=L.RateLimiter(per_ip_capacity=1, per_ip_refill=0.0,
                                          global_capacity=10, global_refill=0.0,
                                          clock=Clock()))
    with respx.mock(assert_all_called=False) as rx:
        site(rx)
        site(rx, host="www.example.com")
        assert scan(svc, "https://example.com/", ip="2001:db8::1")[0] == 200
        assert scan(svc, "https://www.example.com/", ip="2001:db8::2")[0] == 429


# --- M3: --public is loud ------------------------------------------------------------------------

class _FakeHttpd:
    server_address = ("0.0.0.0", 8787)

    def serve_forever(self):
        raise KeyboardInterrupt

    def server_close(self):
        pass


def _serve(monkeypatch, capsys, argv):
    monkeypatch.setattr(srv, "make_server", lambda *a, **k: _FakeHttpd())
    from omnirank.cli import main
    assert main(argv) == 0
    return capsys.readouterr().err


def test_public_bind_prints_a_loud_warning(monkeypatch, capsys):
    err = _serve(monkeypatch, capsys, ["scanner", "serve", "--host", "0.0.0.0", "--public"])
    assert "WARNING" in err and "reverse proxy" in err
    assert "local service" not in err


def test_loopback_bind_is_described_as_local(monkeypatch, capsys):
    err = _serve(monkeypatch, capsys, ["scanner", "serve"])
    assert "local service" in err and "WARNING" not in err
    assert scli._is_loopback("127.0.0.1")


# --- M5/M7/M8: docs match the code ---------------------------------------------------------------

def test_docs_state_the_real_behaviour():
    from pathlib import Path
    doc = (Path(__file__).resolve().parents[1] / "docs" / "scanner.md").read_text()
    assert "public, max-age=300" in doc and "ETag" in doc
    assert "/64" in doc and "scheme" in doc
    assert "robots-unsupported" in doc and "3.11" in doc
    assert "buffering reverse proxy" in doc
    assert "above 60 s" not in doc


def test_get_helper_still_works():
    assert get(service(), "/")[0] == 200
    assert quote("x") == "x"
    assert PAGE


def test_head_declaring_a_huge_length_is_not_refused():
    with respx.mock() as rx, _client() as c:
        rx.head("https://example.com/").mock(return_value=httpx.Response(
            200, stream=httpx.ByteStream(b""), headers={"Content-Length": str(10**12)}))
        assert c.head("https://example.com/").status_code == 200


# --- tightening after mutation testing ----------------------------------------------------------

def test_same_host_with_trailing_dot_or_case_is_not_another_host():
    t = E.ScanTransport(E.ScanPolicy(resolver=resolver()),
                        budget=N.Budget(max_requests=9, max_total_bytes=10**6, seconds=60),
                        target=N.parse_url("https://example.com/"),
                        robots=E.Robots.allow_all())
    with respx.mock(assert_all_called=False) as rx, httpx.Client(transport=t) as c:
        rx.route().mock(return_value=httpx.Response(200, text="ok"))
        assert c.get("https://EXAMPLE.COM./x").status_code == 200
    assert t.not_fetched == []


def test_mixed_script_digits_are_a_policy_error_not_a_crash():
    with pytest.raises(N.PolicyError, match="non-canonical"):
        N.parse_url("http://1２７.0.0.1/")


def test_deadline_reader_raises_once_the_deadline_has_passed():
    clock = Clock()
    a, b = socket.socketpair()
    try:
        b.sendall(b"GET / HTTP/1.0\r\n")
        reader = srv._DeadlineSocketIO(a, clock() + 5, clock, 10)
        buf = bytearray(64)
        assert reader.readinto(buf) > 0
        clock.t += 6
        b.sendall(b"more")
        with pytest.raises(TimeoutError):
            reader.readinto(buf)
    finally:
        a.close()
        b.close()
