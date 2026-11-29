"""``omnirank scanner serve`` and ``omnirank scanner badge-url``."""
from __future__ import annotations

import argparse
import ipaddress
import sys

from .badge import badge_snippet


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def run_serve(args: argparse.Namespace) -> int:
    if not _is_loopback(args.host) and not args.public:
        print(f"omnirank: refusing to bind {args.host}: the scanner fetches URLs for anyone "
              "who can reach it. Pass --public only behind a reverse proxy or worker you "
              "control (see docs/scanner.md).", file=sys.stderr)
        return 2
    if not 0 <= args.port <= 65535 or not 1 <= args.max_concurrent <= 16 or \
            not 1 <= args.max_pages <= 20:
        print("omnirank: --port 0..65535, --max-concurrent 1..16, --max-pages 1..20",
              file=sys.stderr)
        return 2
    from .engine import ScanLimits
    from .server import make_server
    from .service import ScannerService

    service = ScannerService(limits=ScanLimits(max_pages=args.max_pages),
                             max_concurrent=args.max_concurrent)
    try:
        httpd = make_server(service, args.host, args.port)
    except OSError as exc:
        print(f"omnirank: cannot listen on {args.host}:{args.port} ({exc.strerror})",
              file=sys.stderr)
        return 2
    host, port = httpd.server_address[:2]
    if _is_loopback(args.host):
        print(f"omnirank scanner: listening on http://{host}:{port}/ (local service on "
              "loopback). Ctrl-C stops it.", file=sys.stderr)
    else:
        print("*" * 78 + "\n"
              f"WARNING: omnirank scanner is listening on {host}:{port}, a NON-LOOPBACK "
              "address.\nAnyone who can reach it can make this machine fetch public web "
              "sites. Run it only\nbehind a buffering reverse proxy you control (it "
              "handles slow clients, TLS and\nreal client IPs); the built-in limits are "
              "per process. See docs/scanner.md.\n" + "*" * 78, file=sys.stderr)
        print(f"omnirank scanner: listening on http://{host}:{port}/ (PUBLIC bind). "
              "Ctrl-C stops it.", file=sys.stderr)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


def run_badge_url(args: argparse.Namespace) -> int:
    try:
        print(badge_snippet(args.service, args.url, fmt=args.format))
    except ValueError as exc:
        print(f"omnirank: {exc}", file=sys.stderr)
        return 2
    return 0


def run_cli(args: argparse.Namespace) -> int:
    return {"serve": run_serve, "badge-url": run_badge_url}[args.scanner_command](args)


def add_parser(sub) -> None:
    p = sub.add_parser("scanner", help="Public read-only web scanner service and README "
                                       "badge (rate-limited, robots-respecting)")
    ssub = p.add_subparsers(dest="scanner_command", required=True)
    serve = ssub.add_parser("serve", help="Run the scanner HTTP service (stdlib server)")
    serve.add_argument("--host", default="127.0.0.1",
                       help="Address to bind (default 127.0.0.1; others need --public)")
    serve.add_argument("--port", type=int, default=8787, help="Port (default 8787)")
    serve.add_argument("--public", action="store_true",
                       help="Allow binding a non-loopback address")
    serve.add_argument("--max-concurrent", type=int, default=2,
                       help="Scans running at once (default 2, max 16)")
    serve.add_argument("--max-pages", type=int, default=5,
                       help="Pages per scan: sitemap sample or homepage (default 5, max 20)")
    badge = ssub.add_parser("badge-url", help="Print a README badge snippet for a site")
    badge.add_argument("--service", required=True,
                       help="Base URL of a running scanner, e.g. https://scanner.example.org")
    badge.add_argument("--url", required=True, help="The public site URL to badge")
    badge.add_argument("--format", choices=("markdown", "html", "url"), default="markdown")
