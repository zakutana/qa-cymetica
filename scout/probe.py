"""Read a domain's own pages and keep the sentences that bear on the question. No model, no judgement beyond
"is this worth a judge's time"."""

from __future__ import annotations

import html
import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urljoin

from scout import net

# Claims that AI does the company's work. Strong ones alone earn a judge.
STRONG = re.compile(r"""(?ix)
    \bai[-\s]native\s+(?:company|startup|business|organi[sz]ation|firm|platform|operating)
  | \bagentic(?:ally)[-\s](?:engineered|built|operated|run)
  | \b(?:run|operated|managed|built|written|staffed|developed)\s+(?:entirely\s+|fully\s+|almost\s+entirely\s+)?
      by\s+(?:a\s+(?:team|fleet|swarm)\s+of\s+)?(?:ai|autonomous|claude|llm)[\w\s-]{0,20}?(?:agents?|employees|ai\b)
  | \bai[-\s](?:run|operated)\s+(?:company|business|startup|organi[sz]ation)
  | \bautonomous\s+(?:company|business|organi[sz]ation|startup|enterprise)
  | \bzero[-\s](?:human\s+)?employees?\b | \bno\s+(?:human\s+)?employees\b | \bzero[-\s]human\s+company
  | \bone[-\s]person\s+(?:company|unicorn|startup|business) | \bsolo[-\s]founder
  | \b\d{1,3}(?:\.\d+)?\s?%\s+(?:of\s+)?[^.\n]{0,60}?(?:code|commits|operations|work)\b
      [^.\n]{0,60}?\b(?:ai|claude|agents?)\b
  | \b(?:code|commits)\b[^.\n]{0,80}?\b(?:co-author\s+trailer|written\s+by\s+(?:claude|ai))
  | \bai[-\s](?:authored|written|generated)\s+code
  | \bai\s+(?:employees|workforce|co-?founder|ceo)\b
""")
WEAK = re.compile(r"(?i)\b(ai[-\s]native|ai agents?|autonomous agents?|agentic|agent[-\s](?:run|first|native))\b")
OUTPUT = re.compile(r"(?i)\b(\d[\d,.]*\+?[mk]?\+?\s+(?:commits|lines|apps|products|tools|features|releases|deploys)"
                    r"|shipped|changelog|team of (?:one|two|three|\d)\b)")
INVEST = re.compile(r"(?i)(\$[A-Z]{2,10}\b|\btoken\b|\btokenomics\b|\bpre-?sale\b|\bTGE\b|\bairdrop\b|\binvest(?:ors?|ment)?\b"
                    r"|\braising\b|\bseed round\b|\bSAFE\b|\bcrowdfunding\b|\bNASDAQ\b|\bNYSE\b|0x[0-9a-fA-F]{40})")
FOLLOW = re.compile(r"(?i)/(about|team|company|changelog|ai-native|invest|investors|token|careers)(?:[/?#]|$)")


def visible(page: str) -> str:
    page = re.sub(r"(?is)<(script|style|svg|noscript)\b.*?</\1>", " ", page)
    page = re.sub(r"(?i)<(br|/p|/li|/h\d|/div|/tr)\b[^>]*>", "\n", page)
    return html.unescape(re.sub(r"<[^>]+>", " ", page))


def snippets(url: str, text: str, pattern: re.Pattern, limit: int, taken: set) -> list[dict]:
    found = []
    for match in pattern.finditer(text):
        start, end = max(0, match.start() - 140), min(len(text), match.end() + 200)
        piece = " ".join(text[start:end].split())
        if match.group(0).lower() in taken:
            continue
        taken.add(match.group(0).lower())
        found.append({"url": url, "text": piece})
        if len(found) >= limit:
            break
    return found


def jsonld(page: str) -> dict:
    """The schema.org facts a company states about itself."""
    facts: dict = {}

    def walk(node):
        if isinstance(node, list):
            for item in node:
                walk(item)
        elif isinstance(node, dict):
            kind = str(node.get("@type"))
            if "Organization" in kind or "Corporation" in kind:
                for key in ("name", "description", "foundingDate", "numberOfEmployees"):
                    if node.get(key) and key not in facts:
                        value = node[key]
                        facts[key] = value.get("value") if isinstance(value, dict) else value
                for key in ("founder", "parentOrganization"):
                    value = node.get(key)
                    value = value[0] if isinstance(value, list) and value else value
                    value = value.get("name") if isinstance(value, dict) else value
                    if isinstance(value, str) and key not in facts:
                        facts[key] = value
            for item in node.values():
                if isinstance(item, (dict, list)):
                    walk(item)

    for block in re.findall(r'(?is)<script[^>]*application/ld\+json[^>]*>(.*?)</script>', page):
        try:
            walk(json.loads(block.strip(), strict=False))
        except ValueError:
            continue
    return facts


def probe(domain: str) -> dict:
    base = f"https://{domain}/"
    out: dict = {"domain": domain, "alive": False, "surfaces": [], "org": {}, "ops": [], "output": [],
                 "invest": [], "links": [], "strong": 0, "weak": 0}
    status, home, home_url = net.get(base)
    llms_status, llms, llms_url = net.get(base + "llms.txt")
    if llms_status != 200 or llms.lstrip().startswith("<"):
        llms = ""
    if status != 200 and not llms:
        return out
    out["alive"] = True
    if llms:
        out["surfaces"].append("llms.txt")
    for path, label, key in ((".well-known/agent-card.json", "a2a agent card", '"name"'),
                             (".well-known/mcp", "mcp manifest", '"')):
        code, body, _ = net.get(base + path)
        if code == 200 and body.lstrip().startswith("{") and key in body:
            out["surfaces"].append(label)

    pages = []
    if status == 200:
        out["org"] = jsonld(home)
        pages.append((home_url, visible(home)))
        if out["org"]:
            pages.append((home_url + " (schema.org)", json.dumps(out["org"], ensure_ascii=False)))
    if llms:
        pages.append((llms_url, llms))
        if re.search(r"(?i)/mcp\b|model context protocol", llms):
            out["surfaces"].append("mcp named in llms.txt")
    links = [urljoin(home_url, html.unescape(h)) for h in re.findall(r'href="([^"]+)"', home)] if status == 200 else []
    own = [u for u in dict.fromkeys(links) if net.domain_of(u) == domain and FOLLOW.search(u)]
    for url in own[:4]:
        code, body, final = net.get(url)
        if code == 200:
            pages.append((final, visible(body)))
    out["links"] = sorted({d for d in (net.domain_of(u) for u in links) if d and d != domain})[:40]

    seen_ops, seen_weak, seen_output, seen_invest = set(), set(), set(), set()
    for url, text in pages:
        strong = snippets(url, text, STRONG, 6, seen_ops)
        out["strong"] += len(strong)
        out["ops"] += strong
        out["output"] += snippets(url, text, OUTPUT, 3, seen_output)
        out["invest"] += snippets(url, text, INVEST, 3, seen_invest)
    for url, text in pages:
        if len(out["ops"]) >= 12:
            break
        weak = snippets(url, text, WEAK, 2, seen_weak)
        out["weak"] += len(weak)
        out["ops"] += weak
    out["ops"], out["output"], out["invest"] = out["ops"][:14], out["output"][:8], out["invest"][:8]
    return out


def headcount(value) -> int | None:
    match = re.search(r"\d+", str(value or ""))
    return int(match.group(0)) if match else None


def worth(p: dict) -> int:
    """How much a judge's time this domain earns. 0 is none."""
    if not p.get("alive"):
        return 0
    size = headcount(p["org"].get("numberOfEmployees"))
    tiny = size is not None and size <= 5
    if not p["strong"] and not tiny and not (p["weak"] and len(p["surfaces"]) >= 2 and p["invest"] and p["output"]):
        return 0
    return (min(p["strong"], 6) * 5 + (4 if tiny else 0) + len(p["surfaces"]) + min(len(p["output"]), 4)
            + min(len(p["invest"]), 3) + p["weak"])


def probe_all(domains: list[str], workers: int = 48) -> dict[str, dict]:
    done = {p["domain"]: p for p in net.read_rows("probes.jsonl")}
    todo = [d for d in domains if d not in done]
    print(f"probe: {len(todo)} domains to read, {len(domains) - len(todo)} already read", flush=True)
    with ThreadPoolExecutor(workers) as pool:
        jobs = {pool.submit(probe, d): d for d in todo}
        for number, job in enumerate(as_completed(jobs), 1):
            try:
                result = job.result()
            except Exception as exc:  # one broken site is not a broken run
                result = {"domain": jobs[job], "alive": False, "error": f"{type(exc).__name__}: {exc}"[:200]}
            done[result["domain"]] = result
            net.append_rows("probes.jsonl", [result])
            if number % 500 == 0:
                print(f"probe: {number} of {len(todo)}", flush=True)
    return done
