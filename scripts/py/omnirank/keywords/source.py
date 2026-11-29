"""Where the rows come from: a Search Console CSV export or the read-only Search Analytics
API (``connect.gsc.GscClient.query``). Nothing here writes anything."""
from __future__ import annotations

from datetime import date, timedelta

from .. import clock
from ..packs.gsc import Row as GscCsvRow
from ..packs.gsc import Table, norm_page

DATA_LAG_DAYS = 3          # the newest days of Search Console data are still incomplete
MIN_DAYS, MAX_DAYS = 7, 90
API_MAX_ROWS = 100_000     # fetch_table's default row cap per window


class SourceError(Exception):
    pass


def windows(days: int, end: str | None):
    """(current, previous) as ISO (start, end) pairs of equal length, the previous one
    immediately before the current one. Without ``end`` the window stops DATA_LAG_DAYS before
    today (``omnirank.clock``)."""
    if isinstance(days, bool) or not MIN_DAYS <= days <= MAX_DAYS:
        raise SourceError(f"--days must be {MIN_DAYS}..{MAX_DAYS}")
    today = clock.today()
    if end is None:
        last = today - timedelta(days=DATA_LAG_DAYS)
    else:
        try:
            last = date.fromisoformat(end)
        except ValueError:
            raise SourceError(f"--end {end[:20]!r} is not a YYYY-MM-DD date") from None
        if last > today:
            raise SourceError(f"--end {end} is in the future (today is {today})")
    cur_start = last - timedelta(days=days - 1)
    prev_end = cur_start - timedelta(days=1)
    prev_start = prev_end - timedelta(days=days - 1)
    return ((cur_start.isoformat(), last.isoformat()),
            (prev_start.isoformat(), prev_end.isoformat()))


def fetch_table(client, site: str, start: str, end: str, *, max_rows: int = API_MAX_ROWS) -> Table:
    """Query x page rows for one window as a ``packs.gsc.Table``. Counts are rounded to
    whole numbers (the API reports integers); rows the client rejected count as bad rows."""
    res = client.query(site, start, end, ["query", "page"], max_rows=max_rows)
    table = Table(f"{site} {start}..{end}",
                  columns={"query": "query", "page": "page", "clicks": "clicks",
                           "impressions": "impressions", "position": "position"},
                  delimiter="api", bad_rows=res.skipped, truncated=res.truncated)
    if res.skipped:
        table.bad_sample = f"{res.skipped} API row(s) failed validation"
    for r in res.rows:
        q, p = r.dims.get("query"), r.dims.get("page")
        if not q or not p:
            table.bad_rows += 1
            continue
        table.rows.append(GscCsvRow(q, norm_page(p), round(r.clicks),
                                    round(r.impressions), float(r.position), None))
    return table
