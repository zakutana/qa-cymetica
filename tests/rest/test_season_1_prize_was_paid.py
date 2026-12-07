"""Season 1 of the Cymetica Quest ended with company 14 first and a 100,000 ET10 prize; the ledger holds no such credit.

Read on 2026-12-07: `GET /api/v1/company/season?season=2026-11` (computed 2026-11-30T23:38:24Z) has company 14 at
rank 1, 112.5001 points, `qualifies: true`, `prize_et10: 100000`. `/quest/llms.txt` says "At month end the three
companies with the most points are paid in ET10". `GET /api/v1/account/me/transactions` of that company's owner
holds, from 30 November to 7 December, only ET10 bug-report rewards (1000, 2000, 1000).

**The rule.** The ET10 credited to the winner's owner after the season's last count, bug-report rewards left out,
is at least the prize the season board shows for it.

VERDICTS. failed: those credits sum to less than the prize. passed: they reach it.
inconclusive: a read failed, the board shows no prize for company 14, or the ledger could not be read back to the
end of the season.

NOT asserted: how the payment is labelled, whether it comes in one row or several, or the day it was due.
SAFE: GETs only; the key is sent by the client in the header and never printed or recorded.
"""

from __future__ import annotations

from decimal import Decimal

from qa.marks import Inconclusive, SafetyTier, qa
from qa.measure import Measurement, conclude

CLAIM = "season-1-prize-was-paid"
BOARD = "/api/v1/company/season?season=2026-11"
LEDGER = "/api/v1/account/me/transactions"
COMPANY = 14


def _json(client, url: str):
    try:
        got = client.get(url)
    except Exception as exc:  # noqa: BLE001 - a failed read is not an empty read
        raise Inconclusive(f"{url} could not be read ({type(exc).__name__})")
    if got.status_code != 200:
        raise Inconclusive(f"{url} answered HTTP {got.status_code}")
    try:
        return got.json()
    except Exception as exc:  # noqa: BLE001
        raise Inconclusive(f"{url} did not answer JSON ({type(exc).__name__})")


def _ledger_since(client, since: str) -> list[dict]:
    """The ledger down to `since` (newest first, 20 rows a page)."""
    rows: list[dict] = []
    for offset in range(0, 6000, 20):
        body = _json(client, f"{LEDGER}?offset={offset}")
        page = body.get("transactions") or []
        rows += page
        if not body.get("has_more") or (page and str(page[-1]["created_at"]) < since):
            return [r for r in rows if str(r["created_at"]) >= since]
    raise Inconclusive(f"6000 rows read and still newer than {since}")


@qa(component="rest.company", tier=SafetyTier.SAFE, surface="rest", claim=CLAIM)
def test_season_1_prize_was_paid(rest_trusted):
    """The prize the final board shows, against the ET10 that reached the winner's owner since."""
    board = _json(rest_trusted, BOARD)
    row = next((r for r in board.get("rows") or [] if r.get("company_id") == COMPANY), None)
    if board.get("season") != "2026-11" or row is None or not row.get("prize_et10"):
        raise Inconclusive("the 2026-11 board shows no prize for company 14; nothing to compare")
    prize = Decimal(str(row["prize_et10"]))
    since = str(board.get("computed_at") or "").replace("Z", "+00:00")
    if not since.startswith("2026-11"):
        raise Inconclusive(f"the board's computed_at is not in the season: {board.get('computed_at')}")
    rows = _ledger_since(rest_trusted, since)
    credits = [r for r in rows if r.get("currency") == "ET10" and Decimal(str(r["amount"])) > 0
               and "bug-report reward" not in str(r.get("description") or "")]
    paid = sum((Decimal(str(r["amount"])) for r in credits), Decimal("0"))
    conclude(Measurement(
        verdict="passed" if paid >= prize else "failed",
        reason=(f"rank {row.get('rank')}, {row.get('total')} points, prize {prize} ET10; ET10 credited since "
                f"{since[:10]} without bug rewards: {paid} in {len(credits)} rows"),
        left={"et10_credited": str(paid)},
        right={"prize_et10": str(prize)},
        population={"board_computed_at": board.get("computed_at"), "ledger_rows_read": len(rows)},
        sources={"board": f"GET {BOARD}", "ledger": f"GET {LEDGER}",
                 "credential": "X-API-Key, trusted tier (value never recorded)"},
        claim_id=CLAIM))
