"""The model calls. Each is a headless `claude -p` in an empty folder, with no settings, no memory and no
project file, so it knows only what it is handed."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from scout import net

RUBRIC = Path(__file__).with_name("rubric.md")
BATCH = 6


class NoModel(RuntimeError):
    """The CLI cannot answer at all (not found, signed out): stop, never score anything as zero."""


def cli() -> str:
    found = os.environ.get("SCOUT_CLAUDE") or shutil.which("claude") or os.environ.get("CLAUDE_CODE_EXECPATH")
    if not found:
        raise NoModel("no claude executable: set SCOUT_CLAUDE")
    return found


def ask(prompt: str, *, system: str, tools: str = "", model: str = "sonnet", timeout: int = 600) -> str:
    # A child that inherits this session's variables is not a fresh one.
    keep = ("CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CONFIG_DIR", "CLAUDE_CODE_GIT_BASH_PATH")
    env = {k: v for k, v in os.environ.items()
           if k in keep or not (k.startswith("CLAUDE") or k == "ANTHROPIC_BASE_URL")}
    command = [cli(), "-p", "--output-format", "json", "--model", model, "--tools", tools,
               "--strict-mcp-config", "--setting-sources", "", "--no-session-persistence",
               "--system-prompt", system]
    if tools:
        command += ["--allowedTools", tools]
    with tempfile.TemporaryDirectory() as empty:
        done = subprocess.run(command, input=prompt, cwd=empty, env=env, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout)
    try:
        body = json.loads(done.stdout)
    except ValueError:
        raise NoModel(f"claude exit {done.returncode}: {(done.stderr or done.stdout)[:300]}") from None
    if body.get("is_error"):
        raise NoModel(f"claude: {str(body.get('result'))[:300]}")
    return body.get("result") or ""


def json_array(text: str) -> list:
    start, end = text.find("["), text.rfind("]")
    if start < 0 or end <= start:
        raise ValueError(f"no JSON array in: {text[:200]!r}")
    return json.loads(text[start:end + 1], strict=False)


def check() -> None:
    ask("Reply with exactly: OK", system="You answer tersely.", model="haiku", timeout=120)


# Sources that are a market or a filed round: being named there is itself a fact about buying.
VENUES = {"defillama", "coingecko", "geckoterminal", "dexscreener", "virtuals", "livecoinwatch", "alchemy",
          "sec_edgar"}


def dossier(candidate: dict, probe: dict) -> dict:
    cut = lambda rows, n: [{"url": r["url"], "text": r["text"][:320]} for r in rows[:n]]
    return {"domain": candidate["domain"], "name": candidate["name"], "named_by": candidate["seen"][:4],
            "listed_where": [x for x in candidate["seen"] if x["source"] in VENUES],
            "own_site": {"surfaces": probe["surfaces"], "schema_org": probe["org"],
                         "about_who_does_the_work": cut(probe["ops"], 10), "output": cut(probe["output"], 5),
                         "money": cut(probe["invest"], 5)}}


def _batch(dossiers: list[dict], model: str) -> list[dict]:
    wanted = {d["domain"] for d in dossiers}
    prompt = "\n\n".join(f"DOSSIER {d['domain']}\n{json.dumps(d, ensure_ascii=False)}" for d in dossiers)
    for attempt in (1, 2):
        try:
            answers = json_array(ask(prompt, system=RUBRIC.read_text(encoding="utf-8"), model=model))
        except (ValueError, subprocess.TimeoutExpired) as exc:
            if attempt == 2:
                print(f"judge: a batch gave no answer ({type(exc).__name__}): {sorted(wanted)}", flush=True)
                return []
            continue
        rows = []
        for a in answers:
            if isinstance(a, dict) and a.get("domain") in wanted:
                a["a"], a["b"] = (max(0, min(3, int(a.get(k) or 0))) for k in ("a", "b"))
                rows.append(a)
        return rows
    return []


def judge_all(items: list[dict], model: str = "sonnet", workers: int = 4,
              store: str = "judged.jsonl") -> dict[str, dict]:
    """`items` are dossiers. Answers are kept as they come, so a stopped run goes on where it was."""
    done = {r["domain"]: r for r in net.read_rows(store)}
    todo = [d for d in items if d["domain"] not in done]
    print(f"judge: {len(todo)} to score, {len(items) - len(todo)} already scored", flush=True)
    if not todo:
        return done
    batches = [todo[i:i + BATCH] for i in range(0, len(todo), BATCH)]
    with ThreadPoolExecutor(workers) as pool:
        jobs = [pool.submit(_batch, b, model) for b in batches]
        for number, job in enumerate(as_completed(jobs), 1):
            rows = job.result()
            net.append_rows(store, rows)
            done.update({r["domain"]: r for r in rows})
            print(f"judge: batch {number} of {len(batches)}", flush=True)
    return done
