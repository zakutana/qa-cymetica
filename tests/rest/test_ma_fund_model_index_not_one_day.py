"""The M&A Ripple Fund's model index doubles in one day (2026-11-24) while the fund's own executed series moves 1.7 % (2026-12-17).

`GET /api/v1/ma-fund/history` (the page's "Index price $183.67", "Model, all tracked deals +83.67%" and its chart) goes from
91.82 on 2026-11-23 to 183.81 on 2026-11-24, +100.2 % in one day. The same day `GET /api/v1/ma-fund/performance` (live broker
fills) moves 98.92 -> 100.60 (+1.7 %) and SPY moves -0.5 %. The page lists one basket for that entry day, "TPG -> BILL",
return +775.46 %, 3 legs. Without that one day the model ends at 91.76, i.e. -8.2 %, where the executed fills read -7.14 %.

**The rule.** No single day of the model index is a move of more than MAX_DAY (25 %) while the executed series moves less than
QUIET (5 %) the same day. An index that equal-weights every open basket cannot move that far on a
market where the executed fund and the S&P 500 barely moved, unless a price in it is wrong or one print dominates.

VERDICTS. failed: such a day exists in the model series. passed: none does. inconclusive: either read failed, or the two series
share no day.

NOT asserted: which price is wrong (basket names are withheld), or that the executed series is right; only that the two disagree
on one day by a factor the method cannot explain by weighting.
SAFE: two anonymous GETs.
"""

from __future__ import annotations

from qa.marks import Inconclusive, SafetyTier, qa
from qa.measure import Measurement, conclude

CLAIM = "ma-fund-model-index-not-one-day"
MAX_DAY = 0.25
QUIET = 0.05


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


def jumps(model: list[tuple[str, float]], executed: dict[str, float]) -> list[dict]:
    """Days on which the model moved more than MAX_DAY and the executed series moved less than QUIET."""
    out = []
    for (d0, v0), (d1, v1) in zip(model, model[1:]):
        m = v1 / v0 - 1
        if abs(m) <= MAX_DAY or d0 not in executed or d1 not in executed:
            continue
        e = executed[d1] / executed[d0] - 1
        if abs(e) < QUIET:
            out.append({"day": d1, "model_pct": round(100 * m, 1), "executed_pct": round(100 * e, 1)})
    return out


@qa(component="rest.company", tier=SafetyTier.SAFE, surface="rest", claim=CLAIM)
def test_ma_fund_model_index_not_one_day(rest_anon):
    """The model's biggest single day against the executed fills' move on the same day."""
    hist = _json(rest_anon, "/api/v1/ma-fund/history")
    perf = _json(rest_anon, "/api/v1/ma-fund/performance")
    try:
        model = [(p["t"], float(p["v"])) for p in hist["points"]]
        executed = {p["date"]: float(p["index"]) for p in perf["series"]}
    except Exception as exc:  # noqa: BLE001
        raise Inconclusive(f"the series could not be read ({type(exc).__name__})")
    if not set(d for d, _ in model) & set(executed):
        raise Inconclusive("the model and the executed series share no day")
    bad = jumps(model, executed)
    last = model[-1]
    conclude(Measurement(
        verdict="failed" if bad else "passed",
        reason=(f"model days beyond {MAX_DAY:.0%} while the fills moved under {QUIET:.0%}: {bad or 'none'}; model ends at "
                f"{last[1]:.2f} on {last[0]}"),
        left={"model_jump_days": bad},
        right={"max_day_move": MAX_DAY, "executed_quiet_below": QUIET},
        population={"model_points": len(model), "executed_points": len(executed), "terminal": last[0]},
        sources={"model": "GET /api/v1/ma-fund/history points[]", "executed": "GET /api/v1/ma-fund/performance series[]"},
        claim_id=CLAIM))
