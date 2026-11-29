"""Custom extraction: ``name=css:SELECTOR``, ``name=xpath:EXPR`` or ``name=regex:PATTERN``.

* CSS runs through BeautifulSoup ``select`` (soupsieve); XPath through lxml. Both work on
  a document the fetcher already capped (``--max-page-bytes``), so their cost is bounded
  by the page size.
* Regex is the one an author can make catastrophic (``(a+)+$``). Python's ``re`` cannot be
  interrupted mid-match, so patterns run in a separate worker process with a wall-clock
  budget per page (default 2 s). On timeout the worker is killed and restarted and the
  value is recorded as ``None`` with the error ``timeout`` -- never a partial guess.
  Patterns are also limited to 500 characters and back-references are refused. At most
  100 matches per page and the first 1,000,000 characters of the HTML are searched.
"""
from __future__ import annotations

import multiprocessing
import re
from dataclasses import dataclass

import soupsieve
from lxml import etree
from lxml import html as lxml_html

from .text import clean

_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,39}")
_BACKREF = re.compile(r"\\[1-9]|\(\?P=")
MAX_PATTERN = 500
MAX_VALUES = 20
MAX_REGEX_MATCHES = 100
MAX_REGEX_TEXT = 1_000_000
STARTUP_SECONDS = 60.0


class ExtractError(ValueError):
    pass


@dataclass(frozen=True)
class Extractor:
    name: str
    kind: str          # "css" | "xpath" | "regex"
    expr: str


def parse_extractor(spec: str) -> Extractor:
    name, sep, rest = spec.partition("=")
    if not sep or not _NAME.fullmatch(name):
        raise ExtractError(f"--extract {spec[:60]!r}: expected name=css:SEL, name=xpath:EXPR "
                           "or name=regex:PAT (name: letters, digits, '_' or '-')")
    kind, sep, expr = rest.partition(":")
    if not sep or kind not in ("css", "xpath", "regex") or not expr:
        raise ExtractError(f"--extract {name}: the kind must be css:, xpath: or regex: "
                           "followed by an expression")
    if len(expr) > MAX_PATTERN:
        raise ExtractError(f"--extract {name}: expression longer than {MAX_PATTERN} characters")
    try:
        if kind == "css":
            soupsieve.compile(expr)
        elif kind == "xpath":
            etree.XPath(expr)
        else:
            if _BACKREF.search(expr):
                raise ExtractError(f"--extract {name}: back-references are not supported")
            re.compile(expr)
    except ExtractError:
        raise
    except Exception as exc:  # noqa: BLE001 - each library has its own error type
        raise ExtractError(f"--extract {name}: invalid {kind} expression: "
                           f"{clean(exc, 120)}") from None
    return Extractor(name, kind, expr)


def _values(items) -> list[str]:
    return [clean(v, 500) for v in items][:MAX_VALUES]


def run_css(expr: str, soup) -> list[str]:
    return _values(el.get_text(" ") for el in soup.select(expr, limit=MAX_VALUES))


def run_xpath(expr: str, html: str) -> list[str]:
    try:
        doc = lxml_html.fromstring(html)
    except (etree.ParserError, ValueError):
        return []
    result = doc.xpath(expr)
    if not isinstance(result, list):
        return _values([str(result)])
    out = []
    for item in result[:MAX_VALUES]:
        out.append(item.text_content() if hasattr(item, "text_content") else str(item))
    return _values(out)


# --- regex in a killable worker -----------------------------------------------------------

def _regex_worker(conn) -> None:            # pragma: no cover - runs in the child process
    conn.send("ready")
    while True:
        try:
            msg = conn.recv()
        except EOFError:
            return
        if msg is None:
            return
        pattern, text, limit = msg
        out: list[str] = []
        try:
            for m in re.finditer(pattern, text):
                out.append(m.group(1) if m.re.groups else m.group(0))
                if len(out) >= limit:
                    break
        except re.error:
            out = []
        conn.send([o or "" for o in out])


class RegexRunner:
    def __init__(self, budget_seconds: float = 2.0):
        self.budget = budget_seconds
        self._ctx = multiprocessing.get_context("spawn")
        self._proc = None
        self._conn = None

    def _start(self) -> None:
        parent, child = self._ctx.Pipe()
        proc = self._ctx.Process(target=_regex_worker, args=(child,), daemon=True)
        proc.start()
        child.close()
        self._proc, self._conn = proc, parent
        if not parent.poll(STARTUP_SECONDS) or parent.recv() != "ready":
            self.close()
            raise RuntimeError("the regex worker process did not start")

    def findall(self, pattern: str, text: str) -> list[str] | None:
        """Matches (group 1 if the pattern has groups), or None when the budget ran out."""
        if self._proc is None or not self._proc.is_alive():
            self._start()
        self._conn.send((pattern, text[:MAX_REGEX_TEXT], MAX_REGEX_MATCHES))
        if self._conn.poll(self.budget):
            try:
                return [clean(v, 500) for v in self._conn.recv()]
            except EOFError:
                pass
        self.close()
        return None

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except OSError:
                pass
        if self._proc is not None:
            if self._proc.is_alive():
                self._proc.kill()
            self._proc.join(5)
        self._proc = self._conn = None
