"""A tiny stdlib HTTP server around ``ScannerService.handle_request`` (local use; see
docs/scanner.md for putting it behind a worker or reverse proxy -- NOT DEPLOYED)."""
from __future__ import annotations

import io
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .limits import client_key
from .service import ScannerService

MAX_BODY = 1024          # GET/HEAD carry no body; anything declared above this is refused
MAX_CONNECTIONS = 32     # open connections, whole server
MAX_PER_IP = 4           # open connections per client (IPv4 address or IPv6 /64)
SOCKET_TIMEOUT = 10      # seconds per socket operation
HEADER_DEADLINE = 10.0   # seconds for the WHOLE request (line, headers, body) to arrive


class _DeadlineSocketIO(io.RawIOBase):
    """Raw reads from the client socket under one total deadline: each recv waits at most
    the time left, and a read after the deadline raises TimeoutError (the stdlib handler
    then drops the connection without answering). A per-operation timeout alone lets a
    slow-loris client keep a thread for ever by sending one byte every few seconds."""

    def __init__(self, sock, deadline: float, clock, per_op: float):
        super().__init__()
        self._sock, self._deadline, self._clock, self._per_op = sock, deadline, clock, \
            per_op

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        remaining = self._deadline - self._clock()
        if remaining <= 0:
            raise TimeoutError("request not received within the deadline")
        self._sock.settimeout(min(self._per_op, remaining))
        return self._sock.recv_into(buffer)


class Handler(BaseHTTPRequestHandler):
    server_version = "OmniRank-Scanner"
    sys_version = ""
    protocol_version = "HTTP/1.0"
    timeout = SOCKET_TIMEOUT

    def setup(self) -> None:
        super().setup()
        clock = getattr(self.server, "clock", time.monotonic)
        limit = getattr(self.server, "header_deadline", HEADER_DEADLINE)
        self.rfile = io.BufferedReader(_DeadlineSocketIO(
            self.connection, clock() + limit, clock, SOCKET_TIMEOUT))

    def version_string(self) -> str:
        return self.server_version

    def log_message(self, format, *args) -> None:
        """No access log: the scanner keeps no record of who asked for what."""

    def _send(self, status: int, headers, body: bytes) -> None:
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD" and body:
            self.wfile.write(body)

    def _handle(self) -> None:
        service: ScannerService = self.server.service  # type: ignore[attr-defined]
        length = self.headers.get("Content-Length")
        if self.headers.get("Transfer-Encoding") or (
                length is not None and (not length.isdigit() or int(length) > MAX_BODY)):
            status, headers, body = service.handle_request(
                "GET", "/", "", {}, b"x", client_ip=self.client_address[0])
            self.close_connection = True
            self._send(status, headers, body)
            return
        body = self.rfile.read(int(length)) if length else b""
        path, _, query = self.path.partition("?")
        status, headers, out = service.handle_request(
            self.command, path, query, self.headers, body, client_ip=self.client_address[0])
        self._send(status, headers, out)

    do_GET = do_HEAD = do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _handle


class ScannerHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    clock = staticmethod(time.monotonic)
    header_deadline = HEADER_DEADLINE

    def __init__(self, address, service: ScannerService, max_connections: int =
                 MAX_CONNECTIONS, *, bind_and_activate: bool = True):
        self.service = service
        self._connections = threading.BoundedSemaphore(max_connections)
        self._per_ip: dict[str, int] = {}
        self._per_ip_lock = threading.Lock()
        super().__init__(address, Handler, bind_and_activate)

    def _admit(self, ip: str) -> bool:
        key = client_key(ip)
        with self._per_ip_lock:
            if self._per_ip.get(key, 0) >= MAX_PER_IP:
                return False
            self._per_ip[key] = self._per_ip.get(key, 0) + 1
            return True

    def _release(self, ip: str) -> None:
        key = client_key(ip)
        with self._per_ip_lock:
            left = self._per_ip.get(key, 0) - 1
            if left > 0:
                self._per_ip[key] = left
            else:
                self._per_ip.pop(key, None)

    def process_request(self, request, client_address):
        ip = str(client_address[0])
        if not self._admit(ip):
            self.shutdown_request(request)       # over the per-client cap: drop
            return
        if not self._connections.acquire(blocking=False):
            self._release(ip)
            self.shutdown_request(request)       # over the connection cap: drop
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._connections.release()
            self._release(ip)
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._connections.release()
            self._release(str(client_address[0]))


def make_server(service: ScannerService, host: str, port: int) -> ScannerHTTPServer:
    return ScannerHTTPServer((host, port), service)
