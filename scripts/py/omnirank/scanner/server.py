"""A tiny stdlib HTTP server around ``ScannerService.handle_request`` (local use; see
docs/scanner.md for putting it behind a worker or reverse proxy -- NOT DEPLOYED)."""
from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .service import ScannerService

MAX_BODY = 1024          # GET/HEAD carry no body; anything declared above this is refused
MAX_CONNECTIONS = 32
SOCKET_TIMEOUT = 10      # seconds per socket operation (slow-loris guard)


class Handler(BaseHTTPRequestHandler):
    server_version = "OmniRank-Scanner"
    sys_version = ""
    protocol_version = "HTTP/1.0"
    timeout = SOCKET_TIMEOUT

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

    def __init__(self, address, service: ScannerService, max_connections: int =
                 MAX_CONNECTIONS):
        self.service = service
        self._connections = threading.BoundedSemaphore(max_connections)
        super().__init__(address, Handler)

    def process_request(self, request, client_address):
        if not self._connections.acquire(blocking=False):
            self.shutdown_request(request)       # over the connection cap: drop
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._connections.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._connections.release()


def make_server(service: ScannerService, host: str, port: int) -> ScannerHTTPServer:
    return ScannerHTTPServer((host, port), service)
