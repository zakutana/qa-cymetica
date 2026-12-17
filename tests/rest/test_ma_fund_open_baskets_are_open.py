"""The M&A Ripple Fund page counts 12 "Open baskets"; 10 of them entered in August and early September and have held 0 days (2026-12-17).

On https://cymetica.com/ma-fund the tile "Open baskets 12" counts the table rows with status "open". Ten of them read
"open 0/5d", "0/8d" or "0/10d", return "-", and were entered between 2026-08-22 and 2026-09-07, 100 to 117 days before the page
was read; only two (2026-12-14, 2026-12-15) are baskets in their holding days.

**The rule.** A basket shown as open has held at least one day when it was entered more than MAX_AGE (14) days ago.

VERDICTS. failed: one or more "open" rows older than that read 0 days held. passed: none does.
inconclusive: the page could not be read or holds no table row to compare.

NOT asserted: why they never opened, or how the index treats them (its method says it equal-weights every open basket).
SAFE: one anonymous GET of the page.
"""

from __future__ import annotations

import html
import re
from datetime import date

from qa.marks import Inconclusive, SafetyTier, qa
from qa.measure import Measurement, conclude

CLAIM = "ma-fund-open-baskets-are-open"
PATH = "/ma-fund"
MAX_AGE = 14


def rows_of(page: str) -> list[list[str]]:
    """The cells of each table row of the page, tags removed."""
    out = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", page, flags=re.S):
        cells = [re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", c))).strip()
                 for c in re.findall(r"<td[^>]*>(.*?)</td>", tr, flags=re.S)]
        if len(cells) >= 6:
            out.append(cells)
    return out


def stale_open(rows: list[list[str]], today: date) -> list[str]:
    """Open rows entered more than MAX_AGE days ago that have held 0 days."""
    out = []
    for c in rows:
        name, entered, status, hold = c[0], c[2], c[3], c[4]
        if status != "open" or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", entered):
            continue
        age = (today - date.fromisoformat(entered)).days
        if age > MAX_AGE and hold.startswith("0/"):
            out.append(f"{name} ({entered}, {hold}, {age} days ago)")
    return out


@qa(component="rest.company", tier=SafetyTier.SAFE, surface="rest", claim=CLAIM)
def test_ma_fund_open_baskets_are_open(rest_anon):
    """The page's open rows against the days they have held."""
    try:
        got = rest_anon.get(PATH, headers={"Accept": "text/html"})
    except Exception as exc:  # noqa: BLE001 - a failed read is not an empty read
        raise Inconclusive(f"{PATH} could not be read ({type(exc).__name__})")
    if got.status_code != 200:
        raise Inconclusive(f"{PATH} answered HTTP {got.status_code}")
    rows = rows_of(got.text)
    if not rows:
        raise Inconclusive("no table row on the page")
    opened = [c for c in rows if c[3] == "open"]
    bad = stale_open(rows, date.today())
    conclude(Measurement(
        verdict="failed" if bad else "passed",
        reason=f"{len(opened)} open rows, {len(bad)} entered over {MAX_AGE} days ago with 0 days held: {bad[:3]}",
        left={"open_rows_with_0_days_held": len(bad)},
        right={"open_rows": len(opened)},
        population={"rows": len(rows)},
        sources={"page": f"GET {PATH} table rows"},
        claim_id=CLAIM))
