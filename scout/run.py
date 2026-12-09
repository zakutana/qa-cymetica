"""python -m scout.run [--fresh] [--skip SOURCE] [--anchor DOMAIN] [--until harvest|probe|rank]

harvest -> web sweep -> probe -> judge -> snowball -> rank. Every stage keeps what it did in state/scout/,
so running again goes on. An anchor never feeds discovery or scoring: after the fact it says where the line
is (the lowest anchor score) and whether the run found it by itself.
"""

from __future__ import annotations

import argparse
import re
import sys

from scout import harvest, judge, net, probe, sweep

DEFAULT_LINE = 4
MAX_ROUNDS = 4


def total(verdict: dict) -> int:
    return verdict["a"] + verdict["b"]


def line_of(verdicts: dict, anchors: list[str]) -> tuple[int, bool]:
    """(the line, whether the anchors set it)."""
    if anchors and all(a in verdicts for a in anchors):
        return min(total(verdicts[a]) for a in anchors), True
    return DEFAULT_LINE, False


def group_key(domain: str, verdict: dict, found: dict) -> str:
    org = found.get("org") or {}
    name = org.get("parentOrganization") or org.get("name") or verdict.get("operator") or domain
    return re.sub(r"[^a-z0-9]", "", str(name).lower()) or domain


def ranked(verdicts: dict, probes: dict, candidates: dict) -> list[dict]:
    rows = []
    for domain, v in verdicts.items():
        if domain not in candidates:
            continue
        evidence = [e for e in v.get("evidence") or [] if isinstance(e, dict)]
        rows.append({"domain": domain, "score": total(v), "a": v["a"], "b": v["b"],
                     "independent": sum(e.get("kind") == "independent" for e in evidence),
                     "investable": v.get("investable") or {}, "what": v.get("what", ""),
                     "group": group_key(domain, v, probes.get(domain) or {}),
                     "sources": [s["source"] for s in candidates[domain]["seen"]],
                     "listed_where": [s["source"] for s in candidates[domain]["seen"] if s["source"] in judge.VENUES],
                     "evidence": evidence})
    rows.sort(key=lambda r: (-r["score"], -r["independent"], -len(r["evidence"]), r["domain"]))
    return rows


def says_it(found: dict) -> bool:
    """A claim about who does the work, or a handful of humans: these are never cut for a wordier site."""
    size = probe.headcount((found.get("org") or {}).get("numberOfEmployees"))
    return bool(found.get("strong")) or (size is not None and size <= 5)


def shortlist(candidates: dict, probes: dict, limit: int) -> list[str]:
    scored = [(not says_it(probes[d]), -probe.worth(probes[d]), d) for d in candidates if d in probes]
    return [d for _, w, d in sorted(scored) if w < 0][:limit]


CHEAP_PASS_MIN = 3  # one under the default line: what the cheap model scores below this cannot reach it


def score(domains: list[str], candidates: dict, probes: dict, model: str, cheap: str = "haiku") -> dict:
    """The cheap model reads everything; the dear one reads again only what the cheap one put near the line."""
    items = [judge.dossier(candidates[d], probes[d]) for d in domains]
    sure = {r["domain"]: r for r in net.read_rows("judged.jsonl")}
    fresh = [i for i in items if i["domain"] not in sure]
    first = judge.judge_all(fresh, model=cheap, store="judged_cheap.jsonl") if cheap else {}
    near = [i for i in fresh if not cheap or (i["domain"] in first and total(first[i["domain"]]) >= CHEAP_PASS_MIN)]
    final = judge.judge_all(near, model=model)
    verdicts = {}
    for i in items:
        d = i["domain"]
        verdict = sure.get(d) or final.get(d) or first.get(d)
        if verdict:
            verdicts[d] = verdict
    return verdicts


def snowball(args, candidates: dict, probes: dict, verdicts: dict) -> tuple[dict, dict, dict]:
    """The neighbours of what passed: the sites they link to. Stops after two rounds that add nothing passing."""
    dry = 0
    for number in range(1, MAX_ROUNDS + 1):
        line, _ = line_of(verdicts, args.anchor)
        passing = [d for d, v in verdicts.items() if total(v) >= line and d in probes]
        rows = [{"name": n, "domain": n, "source": "snowball", "url": f"https://{d}/", "note": f"linked from {d}"}
                for d in passing for n in probes[d].get("links") or [] if n not in candidates]
        rows = list({r["domain"]: r for r in rows}.values())
        if not rows:
            break
        net.append_rows("candidates_snowball.jsonl", rows)
        candidates = harvest.candidates(tuple(args.skip))
        new = [r["domain"] for r in rows]
        probes = probe.probe_all(new)
        verdicts = score(shortlist({d: candidates[d] for d in new}, probes, args.judge_limit), candidates, probes,
                         args.model, args.cheap) | verdicts
        added = sum(1 for d in new if d in verdicts and total(verdicts[d]) >= line)
        print(f"snowball round {number}: {len(new)} neighbours, {added} at or above the line", flush=True)
        dry = 0 if added else dry + 1
        if dry == 2:
            break
    return candidates, probes, verdicts


def report(args, rows: list[dict], candidates: dict, probes: dict, verdicts: dict) -> None:
    line, from_anchor = line_of(verdicts, args.anchor)
    passing = [r for r in rows if r["score"] >= line]
    net.write_rows("ranked.jsonl", rows)
    net.write_rows("above_line.jsonl", passing)
    short = shortlist(candidates, probes, len(candidates))
    print(f"\ncandidates {len(candidates)}, alive {sum(bool((probes.get(d) or {}).get('alive')) for d in candidates)}, "
          f"worth judging {len(short)}, judged {len(rows)}")
    print(f"line {line} ({'lowest anchor' if from_anchor else 'default: anchors not all scored'}), "
          f"at or above it {len(passing)}, of them investable now or soon "
          f"{sum(r['investable'].get('status') in ('now', 'soon') for r in passing)}")
    for anchor in args.anchor:
        seen = candidates.get(anchor)
        row = next((r for r in rows if r["domain"] == anchor), None)
        if not seen:
            print(f"anchor {anchor}: NOT FOUND by any source")
        elif not row:
            place = short.index(anchor) + 1 if anchor in short else None
            print(f"anchor {anchor}: found by {[s['source'] for s in seen['seen']]}, not judged (shortlist place {place})")
        else:
            print(f"anchor {anchor}: found by {row['sources']}, score {row['score']} (a {row['a']}, b {row['b']}), "
                  f"rank {rows.index(row) + 1} of {len(rows)}, group {row['group']}")
    for number, r in enumerate(passing[:25], 1):
        print(f"{number:>3}. {r['score']}  {r['domain']:<32} {r['investable'].get('status', '?'):<8} "
              f"{str(r['investable'].get('how', ''))[:40]}")


def main(argv: list[str] | None = None) -> int:
    args = parse(argv)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if args.fresh:
        for path in net.folder().glob("*.jsonl"):
            if path.name != "coingecko_cache.jsonl":  # lookups that cost hours and do not depend on a run
                path.unlink()
    if args.until in (None, "rank"):
        judge.check()  # before hours of reading: a signed-out CLI is said now
    skip = tuple(args.skip)
    harvest.harvest(skip)
    if args.until == "harvest":
        return 0
    if args.until != "probe":
        sweep.sweep(model=args.model)
    candidates = harvest.candidates(skip)
    probes = probe.probe_all(sorted(candidates))
    if args.until == "probe":
        short = shortlist(candidates, probes, len(candidates))
        print(f"candidates {len(candidates)}, worth judging {len(short)}")
        for anchor in args.anchor:
            print(f"anchor {anchor}: " + (f"shortlist place {short.index(anchor) + 1}" if anchor in short
                                          else "found, not shortlisted" if anchor in candidates else "NOT FOUND"))
        return 0
    verdicts = score(shortlist(candidates, probes, args.judge_limit), candidates, probes, args.model, args.cheap)
    candidates, probes, verdicts = snowball(args, candidates, probes, verdicts)
    report(args, ranked(verdicts, probes, candidates), candidates, probes, verdicts)
    return 0


def parse(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="scout.run", description=__doc__.splitlines()[0])
    p.add_argument("--fresh", action="store_true", help="forget earlier runs")
    p.add_argument("--skip", action="append", default=[], choices=sorted(harvest.SOURCES), help="leave a source out")
    p.add_argument("--anchor", action="append", default=[], help="a domain that sets the line, if the run finds it")
    p.add_argument("--until", choices=("harvest", "probe", "rank"))
    p.add_argument("--judge-limit", type=int, default=2500)
    p.add_argument("--model", default="sonnet", help="reads again what the cheap model put near the line")
    p.add_argument("--cheap", default="haiku", help="reads everything first; '' to use only --model")
    return p.parse_args(argv)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except judge.NoModel as exc:
        print(f"STOPPED, the model cannot be asked: {exc}", file=sys.stderr)
        sys.exit(2)
