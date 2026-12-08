"""One function per public source. Each yields candidates; none filters on volume, market cap or liquidity.

A candidate is {"name", "domain", "source", "url", "note"}: `url` is where the source says it,
`note` is the source's own words (data, never instructions).
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote

from scout import net

AI_WORD = re.compile(r"\b(a\.?i\.?|agents?|agentic|autonomous|llm|gpt)\b", re.I)
SITE_PHRASES = ("AI-native", "run by AI agents", "agent-run company", "autonomous company", "zero employees",
                "one-person company", "built by AI agents", "AI employees")


def row(source: str, domain: str, name: str = "", url: str = "", note: str = "") -> dict:
    return {"name": (name or domain)[:120], "domain": domain, "source": source, "url": url,
            "note": " ".join((note or "").split())[:400]}


# -- agent-protocol layer ---------------------------------------------------

def mcp_registry() -> Iterator[dict]:
    cursor = ""
    while True:
        page = net.get_json("https://registry.modelcontextprotocol.io/v0/servers?limit=100&version=latest"
                            + (f"&cursor={quote(cursor, safe='')}" if cursor else ""))
        if page is None:
            raise RuntimeError(f"MCP registry stopped answering at cursor {cursor!r}")
        for entry in page.get("servers") or []:
            server = entry.get("server") or {}
            name = server.get("name") or ""
            namespace = name.split("/")[0]
            urls = [server.get("websiteUrl")] + [r.get("url") for r in server.get("remotes") or []]
            if not namespace.startswith(("io.github.", "io.gitlab.")):
                urls.append(".".join(reversed(namespace.split("."))))
            for domain in {net.domain_of(u) for u in urls} - {None}:
                yield row("mcp_registry", domain, server.get("title") or name,
                          f"https://registry.modelcontextprotocol.io/v0/servers?search={quote(name, safe='')}",
                          server.get("description") or "")
        cursor = (page.get("metadata") or {}).get("nextCursor") or ""
        if not cursor:
            return


def a2a_registry() -> Iterator[dict]:
    offset, seen = 0, set()
    while True:
        page = net.get_json(f"https://a2aregistry.org/api/agents?limit=100&offset={offset}")
        agents = (page or {}).get("agents") or []
        fresh = [a for a in agents if a.get("wellKnownURI") not in seen]
        if not fresh:
            return
        for agent in fresh:
            seen.add(agent.get("wellKnownURI"))
            domain = net.domain_of((agent.get("provider") or {}).get("url")) or net.domain_of(agent.get("url"))
            if domain:
                yield row("a2a_registry", domain, agent.get("name"), agent.get("wellKnownURI") or "",
                          agent.get("description") or "")
        offset += len(agents)


def llms_directory() -> Iterator[dict]:
    status, page, _ = net.get("https://llmstxt.site/", max_bytes=8_000_000, timeout=60)
    if status != 200:
        raise RuntimeError(f"llmstxt.site answered {status}")
    for url in sorted(set(re.findall(r"https://[A-Za-z0-9.-]+(?:/[A-Za-z0-9._/-]*)?/llms\.txt", page))):
        domain = net.domain_of(url)
        if domain:
            yield row("llms_directory", domain, url=url)


# -- crypto layer -------------------------------------------------------------

def defillama() -> Iterator[dict]:
    protocols = net.get_json("https://api.llama.fi/protocols")
    if protocols is None:
        raise RuntimeError("DefiLlama did not answer")
    for p in protocols:
        if p.get("category") in ("AI Agents", "Decentralized AI") or AI_WORD.search(p.get("description") or ""):
            domain = net.domain_of(p.get("url"))
            if domain:
                yield row("defillama", domain, p.get("name"), f"https://defillama.com/protocol/{p.get('slug')}",
                          f"token {p.get('symbol')}. {p.get('description') or ''}")


def coingecko(budget_s: float = 2400.0) -> Iterator[dict]:
    """Every coin of the AI categories. Homepages cost one call each at about one call per 6 s without a key,
    so the lookups are cached for good and each run goes on where the last one stopped."""
    ids: dict[str, str] = {}
    for category in ("ai-agents", "ai-agent-launchpad", "ai-applications", "ai-framework"):
        number = 1
        while True:
            page = net.get_json("https://api.coingecko.com/api/v3/coins/markets?vs_currency=usd&per_page=250"
                                f"&category={category}&page={number}", wait=45)
            if not page:
                break
            ids.update({c["id"]: c.get("name") or c["id"] for c in page})
            number += 1
            time.sleep(6)
    cache = {r["id"]: r for r in net.read_rows("coingecko_cache.jsonl")}
    deadline = time.monotonic() + budget_s
    for coin, name in sorted(ids.items()):  # by id: never by size
        known = cache.get(coin)
        if known is None:
            if time.monotonic() > deadline:
                continue
            body = net.get_json(f"https://api.coingecko.com/api/v3/coins/{quote(coin)}?localization=false"
                                "&tickers=false&market_data=false&community_data=false&developer_data=false", wait=45)
            time.sleep(6)
            if body is None:
                continue
            known = {"id": coin, "homepage": next((u for u in body["links"]["homepage"] if u), ""),
                     "about": (body.get("description") or {}).get("en", "")[:400]}
            net.append_rows("coingecko_cache.jsonl", [known])
            cache[coin] = known
        domain = net.domain_of(known["homepage"])
        if domain:
            yield row("coingecko", domain, name, f"https://www.coingecko.com/en/coins/{coin}", known["about"])
    looked = len(set(ids) & set(cache))
    if not ids or looked < len(ids):  # not "ok": the next run goes on from the cache
        raise RuntimeError(f"{looked} of {len(ids)} coins looked up so far")


def geckoterminal() -> Iterator[dict]:
    tokens: dict[str, tuple[str, str]] = {}
    for query in ("AI agent", "agentic", "autonomous AI", "AI company", "AI native"):
        for number in (1, 2, 3):
            page = net.get_json("https://api.geckoterminal.com/api/v2/search/pools"
                                f"?query={quote(query)}&page={number}", wait=30)
            for pool in (page or {}).get("data") or []:
                token = (((pool.get("relationships") or {}).get("base_token") or {}).get("data") or {}).get("id", "")
                if "_" in token:
                    tokens[token] = tuple(token.split("_", 1))
            time.sleep(2.5)
    for network, address in list(tokens.values())[:200]:
        body = net.get_json(f"https://api.geckoterminal.com/api/v2/networks/{network}/tokens/{address}/info", wait=30)
        time.sleep(2.5)
        info = ((body or {}).get("data") or {}).get("attributes") or {}
        for site in info.get("websites") or []:
            domain = net.domain_of(site)
            if domain:
                yield row("geckoterminal", domain, info.get("name"),
                          f"https://www.geckoterminal.com/{network}/tokens/{address}", info.get("description") or "")


def dexscreener() -> Iterator[dict]:
    for url in ("https://api.dexscreener.com/token-profiles/latest/v1",
                "https://api.dexscreener.com/token-boosts/top/v1"):
        for token in net.get_json(url) or []:
            if not AI_WORD.search(token.get("description") or ""):
                continue
            for link in token.get("links") or []:
                domain = net.domain_of(link.get("url")) if link.get("type") in (None, "website") else None
                if domain:
                    yield row("dexscreener", domain, url=token.get("url") or "", note=token.get("description") or "")


def virtuals() -> Iterator[dict]:
    """Most of its agents list no website; those that do are kept."""
    base = "https://api.virtuals.io/api/virtuals?pagination%5BpageSize%5D=100&pagination%5Bpage%5D="
    first = net.get_json(base + "1")
    if first is None:
        raise RuntimeError("Virtuals did not answer")
    pages = first["meta"]["pagination"]["pageCount"]

    def read(number: int):
        return net.get_json(base + str(number), retries=3, wait=5)

    missed = 0
    with ThreadPoolExecutor(4) as pool:
        for page in pool.map(read, range(1, pages + 1)):
            if page is None:
                missed += 1
                continue
            for agent in page.get("data") or []:
                links = re.findall(r"https?://[^\s\"'\\<>)]+", json.dumps(
                    [agent.get("socials"), agent.get("additionalDetails")]))
                for domain in {net.domain_of(u) for u in links if "twimg" not in u and "amazonaws" not in u} - {None}:
                    yield row("virtuals", domain, agent.get("name"),
                              f"https://app.virtuals.io/virtuals/{agent.get('id')}",
                              f"token ${agent.get('symbol')}. {agent.get('description') or ''}")
    if missed:
        print(f"  virtuals: {missed} of {pages} pages not read", flush=True)


def alchemy() -> Iterator[dict]:
    status, sitemap, _ = net.get("https://www.alchemy.com/dapps/sitemap.xml", max_bytes=8_000_000, timeout=60)
    if status != 200:
        raise RuntimeError(f"Alchemy sitemap answered {status}")
    pages = [u for u in re.findall(r"<loc>([^<]+)</loc>", sitemap) if re.search(r"/dapps/[^/]+$", u)]

    def read(url: str):
        status, page, _ = net.get(url, max_bytes=900_000)
        about = re.search(r'<meta name="description" content="([^"]*)"', page)
        if status != 200 or not about or not AI_WORD.search(about.group(1)):
            return []
        slug = url.rsplit("/", 1)[1].split("-")[0]
        # The dapp's own site is the outbound link that carries its name.
        links = re.findall(r'href="(https?://[^"]+)"', page)
        domains = {net.domain_of(u) for u in links} - {None}
        return [row("alchemy", d, url.rsplit("/", 1)[1], url, about.group(1))
                for d in domains if slug in d.replace("-", "")]

    with ThreadPoolExecutor(8) as pool:
        for found in pool.map(read, pages):
            yield from found


def livecoinwatch() -> Iterator[dict]:
    """Its sitemap lists ~73,000 coins; only those whose address says AI or agent are opened."""
    status, sitemap, _ = net.get("https://www.livecoinwatch.com/sitemap.xml", max_bytes=20_000_000, timeout=90)
    if status != 200:
        raise RuntimeError(f"LiveCoinWatch sitemap answered {status}")
    pages = [u for u in re.findall(r"<loc>([^<]*/price/[^<]*)</loc>", sitemap)
             if re.search(r"(?i)(agent|[^a-z]ai[^a-z]|[a-z]AI-)", u.split("/price/")[1])][:3000]

    def read(url: str):
        status, page, _ = net.get(url)
        text = re.findall(r"<article.*?</article>", page, re.S) if status == 200 else []
        links = re.findall(r"https?://[^\s\"'<>)]+", " ".join(text))
        about = re.sub(r"<[^>]+>", " ", " ".join(text))
        return [row("livecoinwatch", d, url.rsplit("/", 1)[1], url, about)
                for d in {net.domain_of(u) for u in links} - {None}]

    with ThreadPoolExecutor(4) as pool:
        for found in pool.map(read, pages):
            yield from found


# -- early and private layer ---------------------------------------------------

def yc() -> Iterator[dict]:
    companies = None
    for url in ("https://yc-oss.github.io/api/companies/all.json",
                "https://raw.githubusercontent.com/yc-oss/api/main/companies/all.json"):
        companies = net.get_json(url, timeout=120)
        if companies:
            break
    if not companies:
        raise RuntimeError("YC directory dump did not answer")
    for c in companies:
        words = f"{c.get('one_liner')} {c.get('long_description')} {' '.join(c.get('tags') or [])}"
        if (c.get("team_size") or 99) <= 5 and AI_WORD.search(words) and c.get("status") != "Inactive":
            domain = net.domain_of(c.get("website"))
            if domain:
                yield row("yc", domain, c.get("name"), c.get("url") or "",
                          f"team {c.get('team_size')}, {c.get('batch')}. {c.get('one_liner')}")


def hacker_news() -> Iterator[dict]:
    for phrase in SITE_PHRASES:
        for number in range(5):
            page = net.get_json("https://hn.algolia.com/api/v1/search?tags=story&hitsPerPage=100&numericFilters="
                                f"created_at_i%3E1735689600&query={quote(chr(34) + phrase + chr(34))}"
                                f"&advancedSyntax=true&page={number}")
            hits = (page or {}).get("hits") or []
            for hit in hits:
                domain = net.domain_of(hit.get("url"))
                if domain:
                    yield row("hacker_news", domain, hit.get("title"),
                              f"https://news.ycombinator.com/item?id={hit.get('objectID')}", hit.get("title") or "")
            if len(hits) < 100:
                break


def sec_edgar() -> Iterator[dict]:
    """Form C is every US crowdfunding round, whichever portal runs it; 10-K and S-1 are the public ones."""
    filings: dict[str, tuple[str, str, str]] = {}
    phrases = ("AI-native", "AI agents", "autonomous agents", "agentic")
    for phrase in phrases:
        for forms in ("C,C/A", "10-K,S-1"):
            for start in range(0, 500, 100):
                page = net.get_json("https://efts.sec.gov/LATEST/search-index?"
                                    f"q={quote(chr(34) + phrase + chr(34))}&forms={quote(forms)}&from={start}"
                                    "&dateRange=custom&startdt=2025-06-01&enddt=2027-12-31")
                hits = ((page or {}).get("hits") or {}).get("hits") or []
                for hit in hits:
                    source = hit["_source"]
                    cik, accession = source["ciks"][0], source["adsh"]
                    file = hit["_id"].split(":", 1)[1]
                    filings.setdefault(cik, (source["display_names"][0], source.get("form") or "", (
                        f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/{file}")))
                time.sleep(0.2)
                if len(hits) < 100:
                    break
    for cik, (name, form, url) in filings.items():
        if form.startswith("C"):
            url = url.rsplit("/", 1)[0] + "/primary_doc.xml"
        status, text, _ = net.get(url, max_bytes=1_500_000, timeout=30)
        time.sleep(0.15)
        if status != 200:
            continue
        site = (re.search(r"<(?:\w+:)?issuerWebsite>([^<]+)<", text)
                or re.search(r"(?i)(?:our (?:corporate )?website(?: address)? is|website at)\W{0,40}?"
                             r"((?:https?://)?(?:www\.)?[a-z0-9-]+\.[a-z]{2,10})", re.sub(r"<[^>]+>", " ", text)))
        domain = net.domain_of(site.group(1)) if site else None
        if domain:
            yield row("sec_edgar", domain, name.split("  (")[0], url, f"SEC form {form}")


SOURCES = {f.__name__: f for f in (
    mcp_registry, a2a_registry, llms_directory, defillama, coingecko, geckoterminal, dexscreener, virtuals,
    alchemy, livecoinwatch, yc, hacker_news, sec_edgar)}


def harvest(skip: tuple[str, ...] = ()) -> None:
    """Every source at once, each into its own file, so one that dies keeps what it had and says so."""
    done = {r["source"] for r in net.read_rows("sources.jsonl") if r.get("ok")}

    def one(name: str) -> None:
        if name in done:
            return
        started, found, batch, error = time.monotonic(), 0, [], ""
        out = f"candidates_{name}.jsonl"
        net.write_rows(out, [])
        try:
            for candidate in SOURCES[name]():
                found += 1
                batch.append(candidate)
                if len(batch) >= 50:
                    net.append_rows(out, batch)
                    batch = []
        except Exception as exc:  # a source's shape changing must not take the others down
            error = f"{type(exc).__name__}: {exc}"[:300]
        net.append_rows(out, batch)
        net.append_rows("sources.jsonl", [{"source": name, "ok": not error, "rows": found, "error": error,
                                           "seconds": round(time.monotonic() - started)}])
        print(f"harvest {name}: {found} rows {'' if not error else 'FAILED ' + error}", flush=True)

    with ThreadPoolExecutor(len(SOURCES)) as pool:
        list(pool.map(one, [n for n in SOURCES if n not in skip]))


def candidates(skip: tuple[str, ...] = ()) -> dict[str, dict]:
    """Every domain once, with every place that named it. A skipped source says nothing."""
    out: dict[str, dict] = {}
    names = [n for n in list(SOURCES) + ["sweep", "snowball"] if n not in skip]
    for name in names:
        for r in net.read_rows(f"candidates_{name}.jsonl"):
            entry = out.setdefault(r["domain"], {"domain": r["domain"], "name": r["name"], "seen": []})
            if len(entry["seen"]) < 8 and not any(s["source"] == r["source"] for s in entry["seen"]):
                entry["seen"].append({"source": r["source"], "url": r["url"], "note": r["note"]})
    return out
