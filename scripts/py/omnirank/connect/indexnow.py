"""IndexNow (spec 10.5): key, key file, changed-URL detection and the gated POST.

* ``generate_key()``: 32 random hex characters from ``secrets`` (protocol: 8-128 of
  ``a-zA-Z0-9-``). The key is PUBLIC by design (it is served at ``/<key>.txt``), so it is
  printed and logged; it is not registered as a secret.
* The key file is created only inside the project root, in a directory that already exists,
  never through a symlink, never over an existing file with other content (``O_EXCL`` +
  ``O_NOFOLLOW``), as a dry run unless ``--send``, with y/N (or ``--yes``), and logged in
  ``.omnirank/connect-log.jsonl`` -- the same rules as ``apply`` (its file-name refusals are
  reused). The apply journal/undo is not used: the change is one new file, and deleting it
  undoes it.
* Changed URLs come from ``git diff --name-status <base>..HEAD``. Each changed file is mapped
  to a URL only through the locator, and only when a URL listed in your sitemap is located
  to that file with ``exact`` confidence and that file serves exactly one sitemap URL.
  Everything else (unlocatable, shared layouts, deleted files) is listed and skipped, never
  guessed.
* More URLs than the cap (default 100) are refused unless ``--all-confirmed``; requests are
  chunked at 10,000 URLs; every URL must be on the key's host.
* Google does not use IndexNow: sitemaps still go to Search Console.
"""
from __future__ import annotations

import os
import re
import secrets as pysecrets
import stat
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

from ..apply.engine import _name_refusal
from ..framework import Detection, detect
from ..locator import locate
from ..packs.xmlsafe import children, first_text, local, read_xml
from .confirm import WriteAction
from .constants import (
    INDEXNOW_ENDPOINT,
    INDEXNOW_HOSTS,
    INDEXNOW_KEY_MAX,
    INDEXNOW_KEY_MIN,
    INDEXNOW_MAX_URLS_PER_REQUEST,
    INDEXNOW_RESPONSES,
)
from .http import ApiClient, ApiError
from .secrets import redact

DEFAULT_CAP = 100
MAX_SITEMAP_URLS = 50_000
GIT_TIMEOUT = 60
_KEY = re.compile(r"^[A-Za-z0-9-]+\Z", re.ASCII)
_HOST = re.compile(r"^(?=.{1,253}\Z)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
                   r"(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*\Z", re.ASCII)
_REF = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._/~^{}@-]{0,199}\Z", re.ASCII)

GOOGLE_NOTE = (
    "Google does not use IndexNow (it is not among the participating engines listed on "
    "indexnow.org, checked 2026-11-29): keep your sitemap submitted in Google Search Console "
    "(`omnirank connect gsc sitemaps submit`). IndexNow notifies participating engines "
    "(indexnow.org names Microsoft Bing, Naver, Seznam.cz, Yandex and Yep; its "
    "searchengines.json also lists Internet Archive and Amazonbot endpoints); it is a "
    "notification, not a guarantee of crawling or indexing [standard].")
_CONTROL = re.compile(r"[\x00-\x20\x7f]")
GIT_HARDENING = ("-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null",
                 "-c", "diff.external=", "-c", "protocol.allow=never", "--no-pager",
                 "--literal-pathspecs")


class IndexNowError(Exception):
    def __init__(self, message: str):
        super().__init__(redact(message))


# --- key ------------------------------------------------------------------------------------

def generate_key() -> str:
    return pysecrets.token_hex(16)


def validate_key(key: str) -> str:
    if (not isinstance(key, str) or not INDEXNOW_KEY_MIN <= len(key) <= INDEXNOW_KEY_MAX
            or not _KEY.match(key)):
        raise IndexNowError(f"an IndexNow key is {INDEXNOW_KEY_MIN}-{INDEXNOW_KEY_MAX} "
                            "characters of a-z, A-Z, 0-9 and '-'")
    return key


def _key_rel(directory: str, key: str) -> str:
    directory = directory or ""
    if directory.startswith(("/", "\\")) or "\\" in directory or re.match(r"^[A-Za-z]:",
                                                                         directory):
        raise IndexNowError(f"--dir {directory[:80]!r} must be a relative directory inside "
                            "the project")
    directory = directory.rstrip("/")
    return f"{directory}/{key}.txt" if directory else f"{key}.txt"


def _check_path(root: Path, rel: str, key: str) -> str:
    """'create' or 'present'; raises for anything unsafe."""
    reason = _name_refusal(rel, (".txt",))
    if reason is not None:
        raise IndexNowError(reason)
    try:
        real_root = root.resolve(strict=True)
    except OSError:
        raise IndexNowError(f"project root {root} does not exist") from None
    parts = PurePosixPath(rel).parts
    current = real_root
    for part in parts[:-1]:
        parent, current = current, current / part
        try:
            info = os.lstat(current)
            names = os.listdir(parent)
        except FileNotFoundError:
            raise IndexNowError(f"{current.relative_to(real_root)} does not exist; create "
                                "the directory your site serves from first (OmniRank does "
                                "not create directories)") from None
        except OSError as exc:
            raise IndexNowError(f"{rel} cannot be inspected ({exc.strerror})") from None
        if part not in names:
            raise IndexNowError(f"{rel}: no entry named exactly {part!r} (case differs)")
        if stat.S_ISLNK(info.st_mode):
            raise IndexNowError(f"{current.relative_to(real_root)} is a symlink; refusing to "
                                "write through it")
        if not stat.S_ISDIR(info.st_mode):
            raise IndexNowError(f"{current.relative_to(real_root)} is not a directory")
    target = current / parts[-1]
    if not target.parent.resolve().is_relative_to(real_root):
        raise IndexNowError(f"{rel} resolves outside the project root")
    try:
        info = os.lstat(target)
    except FileNotFoundError:
        return "create"
    if stat.S_ISLNK(info.st_mode):
        raise IndexNowError(f"{rel} is a symlink; refusing to use or replace it")
    if not stat.S_ISREG(info.st_mode):
        raise IndexNowError(f"{rel} exists and is not a regular file")
    fd = os.open(target, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        data = os.read(fd, 4096)
    finally:
        os.close(fd)
    if data.strip() == key.encode("ascii"):
        return "present"
    raise IndexNowError(f"{rel} already exists with different content; OmniRank never "
                        "overwrites it. Pick another key or check that file.")


def key_file_action(root: str | Path, directory: str, key: str) -> tuple[WriteAction, str]:
    validate_key(key)
    rel = _key_rel(directory, key)
    state = _check_path(Path(root), rel, key)
    return WriteAction(connector="indexnow", action="key-file.create", method="CREATE FILE",
                       url=rel, summary=(f"Create {rel} (inside the project root) containing "
                                         "only the IndexNow key; your site must serve it at "
                                         f"/{PurePosixPath(rel).name}"),
                       body={"content": key}), state


def write_key_file(root: str | Path, rel: str, key: str) -> dict:
    """Create the key file. Each directory is opened relative to its parent with
    O_DIRECTORY | O_NOFOLLOW, and the file with O_CREAT | O_EXCL | O_NOFOLLOW relative to
    the last one, so a directory swapped for a symlink after the check cannot redirect the
    write and an existing file is never truncated."""
    validate_key(key)
    root = Path(root)
    if _check_path(root, rel, key) == "present":
        return {"written": False, "path": rel}
    parts = PurePosixPath(rel).parts
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | nofollow
    fds: list[int] = []
    try:
        try:
            fds.append(os.open(root.resolve(), dir_flags))
            for part in parts[:-1]:
                fds.append(os.open(part, dir_flags, dir_fd=fds[-1]))
            fd = os.open(parts[-1], os.O_WRONLY | os.O_CREAT | os.O_EXCL | nofollow, 0o644,
                         dir_fd=fds[-1])
        except FileExistsError:
            raise IndexNowError(f"{rel} appeared while writing; not touched") from None
        except OSError as exc:
            raise IndexNowError(f"cannot create {rel}: {exc.strerror or exc} (a directory "
                                "may have been replaced by a symlink)") from None
        try:
            os.fchmod(fd, 0o644)
            os.write(fd, key.encode("ascii"))
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        for d in reversed(fds):
            os.close(d)
    return {"written": True, "path": rel}


# --- URLs and payloads -----------------------------------------------------------------------

def _idna(host: str) -> str | None:
    try:
        return host.encode("idna").decode("ascii").lower()
    except (UnicodeError, ValueError):
        return None


def validate_host(host: str) -> str:
    ascii_host = _idna(host or "") if host and not any(c in host for c in "/:@ ") else None
    if not ascii_host or not _HOST.match(ascii_host):
        raise IndexNowError(f"--host {str(host)[:80]!r} must be a bare host name "
                            "(example.com), without scheme, port or path")
    return host


def _on_host(host: str, url: str) -> bool:
    if not isinstance(url, str) or _CONTROL.search(url):
        return False
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or "@" in parts.netloc:
        return False
    if port is not None and port != (443 if parts.scheme == "https" else 80):
        return False
    return bool(parts.hostname) and _idna(parts.hostname) == _idna(host)


def check_urls(host: str, urls: Sequence[str]) -> tuple[list[str], list[str]]:
    validate_host(host)
    ok: list[str] = []
    rejected: list[str] = []
    for url in dict.fromkeys(u for u in urls if u):
        (ok if _on_host(host, url) else rejected).append(url)
    return ok, rejected


def default_key_location(host: str, key: str) -> str:
    return f"https://{host}/{key}.txt"


def payloads(host: str, key: str, key_location: str | None, urls: Sequence[str]) -> list[dict]:
    validate_key(key)
    ok, rejected = check_urls(host, urls)
    if rejected:
        raise IndexNowError(f"{len(rejected)} URL(s) are not on {host} (first: "
                            f"{rejected[0][:200]}); IndexNow rejects them (422). Nothing sent.")
    location = key_location or default_key_location(host, key)
    if not _on_host(host, location):
        raise IndexNowError(f"--key-location {location[:200]} is not on {host}")
    step = INDEXNOW_MAX_URLS_PER_REQUEST
    return [{"host": host, "key": key, "keyLocation": location, "urlList": ok[i:i + step]}
            for i in range(0, len(ok), step)]


def enforce_cap(n: int, cap: int, *, all_confirmed: bool) -> None:
    if n > cap and not all_confirmed:
        raise IndexNowError(
            f"{n} URLs is more than the cap of {cap}. IndexNow asks for changed URLs only "
            "(\"Do not resubmit unchanged URLs\"). If every one of them really changed, "
            "re-run with --all-confirmed; nothing was sent.")


def submit_actions(host: str, key: str, key_location: str | None,
                   urls: Sequence[str]) -> list[WriteAction]:
    chunks = payloads(host, key, key_location, urls)
    return [WriteAction(connector="indexnow", action="submit", method="POST",
                        url=INDEXNOW_ENDPOINT,
                        summary=(f"Notify IndexNow of {len(p['urlList'])} changed URL(s) on "
                                 f"{host} (request {i} of {len(chunks)})"),
                        body=p, public=("key",)) for i, p in enumerate(chunks, 1)]


def make_client(**kw) -> ApiClient:
    return ApiClient(None, allowed_hosts=INDEXNOW_HOSTS, **kw)


def execute(api: ApiClient, action: WriteAction) -> dict:
    try:
        # A write is never retried: a 429/5xx is reported, not re-sent.
        got = api.request("POST", INDEXNOW_ENDPOINT, json_body=action.body, auth=False,
                          raw=True, max_retries=0)
    except ApiError as exc:
        meaning = INDEXNOW_RESPONSES.get(exc.status or 0, "")
        raise IndexNowError(f"{exc}" + (f" -- {meaning}" if meaning else "")) from None
    status = got.get("httpStatus")
    return {"httpStatus": status, "meaning": INDEXNOW_RESPONSES.get(status, "received")}


# --- changed files -> URLs ----------------------------------------------------------------------

def changed_files(root: str | Path, base: str, *,
                  runner: Callable = subprocess.run) -> dict:
    if not isinstance(base, str) or not _REF.match(base) or ".." in base:
        raise IndexNowError(f"--changed-since {str(base)[:60]!r} is not a plain git ref "
                            "(branch, tag, commit or HEAD~N)")
    # --relative (run from --root): paths relative to the root and only files under it,
    # so a site in a subdirectory of the repository maps correctly and the rest of the
    # repository is ignored. Hardened like apply: a commit-to-commit diff compares object
    # ids only (no clean/smudge filter runs), and there is no fsmonitor, hook, external
    # diff or textconv driver, pager or partial-clone lazy fetch.
    cmd = ["git", *GIT_HARDENING, "-C", str(root), "diff", "--name-status", "-z",
           "--no-renames", "--relative", "--no-ext-diff", "--no-textconv", "--no-color",
           f"{base}..HEAD", "--"]
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C", "GIT_PAGER": "cat",
           "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"}
    try:
        done = runner(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=GIT_TIMEOUT,
                      check=False, env=env)
    except (OSError, subprocess.SubprocessError) as exc:
        raise IndexNowError(f"git diff could not run: {exc}") from None
    if done.returncode != 0:
        detail = (done.stderr or b"").decode("utf-8", "replace").strip()[:200]
        raise IndexNowError(f"git diff {base}..HEAD failed: {detail} (is {base} a ref in this "
                            "repository? In a shallow CI clone, fetch more history, e.g. "
                            "actions/checkout with fetch-depth: 0)")
    tokens = (done.stdout or b"").decode("utf-8", "replace").split("\0")
    changed: list[str] = []
    deleted: list[str] = []
    for status, path in zip(tokens[0::2], tokens[1::2], strict=False):
        if not status or not path:
            continue
        (deleted if status.startswith("D") else changed).append(path)
    return {"changed": changed, "deleted": deleted}


def sitemap_urls(path: str | Path) -> list[str]:
    res = read_xml(Path(path))
    if res.root is None:
        raise IndexNowError(f"cannot read the sitemap {path}: {res.problem} {res.detail or ''}")
    if local(res.root.tag) == "sitemapindex":
        raise IndexNowError(f"{path} is a sitemap index; pass one of its child <urlset> "
                            "sitemaps with --sitemap")
    if local(res.root.tag) != "urlset":
        raise IndexNowError(f"{path} is not a <urlset> sitemap")
    urls = [loc for u in children(res.root, "url") if (loc := first_text(u, "loc"))]
    if len(urls) > MAX_SITEMAP_URLS:
        raise IndexNowError(f"{path} lists more than {MAX_SITEMAP_URLS} URLs (the sitemap "
                            "protocol limit)")
    return urls


def changed_urls(root: str | Path, base: str, sitemap: str | Path, host: str, *,
                 detection: Detection | None = None) -> dict:
    root = Path(root)
    ok, off_host = check_urls(host, sitemap_urls(sitemap))
    det = detection or detect(root)
    file_to_urls: dict[str, list[str]] = {}
    for url in ok:
        loc = locate(url, detection=det, root=root)
        if loc.confidence == "exact" and loc.path:
            file_to_urls.setdefault(loc.path, []).append(url)
    diff = changed_files(root, base)
    changed = set(diff["changed"])
    unmapped: list[dict] = []
    for path in diff["changed"]:
        served = file_to_urls.get(path)
        if not served:
            unmapped.append({"path": path, "reason": "no sitemap URL is located (exactly) to "
                                                     "this file; skipped, not guessed"})
        elif len(served) > 1:
            unmapped.append({"path": path, "reason": f"serves {len(served)} sitemap URLs (a "
                                                     "shared layout or template?); skipped "
                                                     "to avoid a mass resubmit"})
    for path in diff["deleted"]:
        unmapped.append({"path": path, "reason": "deleted in this range; a removed URL is not "
                                                 "submitted automatically"})
    urls = [u for path, served in file_to_urls.items() if path in changed and len(served) == 1
            for u in served]
    order = {u: i for i, u in enumerate(ok)}
    urls.sort(key=order.__getitem__)
    return {"urls": urls, "unmapped": unmapped, "off_host_sitemap_urls": len(off_host),
            "framework": det.framework, "base": base}
