"""The scout's only way out: guarded GETs to public hosts, and the files it writes."""

from __future__ import annotations

import ipaddress
import json
import socket
import threading
import time
from urllib.parse import urljoin, urlsplit

import httpx

from qa.client import build_source_client
from qa.paths import state_dir
from qa.safety import CURRENT_TIER, SafetyTier

# Names us to nobody: thousands of strangers' servers see this.
USER_AGENT = "Mozilla/5.0 (compatible; research-crawler/0.1)"
MAX_BYTES = 600_000

# Hosts that carry other people's pages: never a company's own domain.
PLATFORMS = {
    "github.com", "gitlab.com", "x.com", "twitter.com", "t.me", "telegram.me", "discord.gg", "discord.com",
    "linkedin.com", "medium.com", "youtube.com", "youtu.be", "reddit.com", "facebook.com", "instagram.com",
    "google.com", "apple.com", "npmjs.com", "pypi.org", "huggingface.co", "notion.site", "notion.so",
    "substack.com", "producthunt.com", "ycombinator.com", "wikipedia.org", "arxiv.org", "tiktok.com",
    "farcaster.xyz", "warpcast.com", "linktr.ee", "docs.google.com", "forms.gle", "bit.ly", "w3.org",
    "schema.org", "smithery.ai", "glama.ai", "pulsemcp.com", "mcp.so", "dexscreener.com", "coingecko.com",
    "geckoterminal.com", "coinmarketcap.com", "etherscan.io", "basescan.org", "solscan.io", "pump.fun",
    "virtuals.io", "livecoinwatch.com", "alchemy.com", "defillama.com", "sec.gov", "gstatic.com",
    "googleapis.com", "googletagmanager.com", "cloudflare.com", "jsdelivr.net", "unpkg.com",
}
# Subdomains that are a door into a company's own domain, not a company of their own.
DOORS = {"www", "api", "mcp", "docs", "app", "a2a", "agents", "agent", "blog", "m"}

_local = threading.local()


def domain_of(url: str | None) -> str | None:
    """The company-level host of a URL, or None for a platform, an IP or junk."""
    if not url or not isinstance(url, str):
        return None
    url = url.strip()
    if "://" not in url:
        url = "https://" + url
    try:
        host = (urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return None
    if "." not in host or " " in host or "{" in host or host.endswith((".local", ".internal", ".test", ".example")):
        return None
    try:
        ipaddress.ip_address(host)
        return None
    except ValueError:
        pass
    parts = host.split(".")
    while len(parts) > 2 and parts[0] in DOORS:
        parts = parts[1:]
    host = ".".join(parts)
    if any(host == p or host.endswith("." + p) for p in PLATFORMS):
        return None
    return host


def _public(host: str) -> bool:
    """A page or a redirect from a stranger never steers us into this machine or its network."""
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except (OSError, UnicodeError):
        return False
    return bool(infos) and all(ipaddress.ip_address(i[4][0].split("%")[0]).is_global for i in infos)


def _client() -> httpx.Client:
    if not hasattr(_local, "client"):
        _local.client = build_source_client(timeout=15.0, paced=False, user_agent=USER_AGENT)
    return _local.client


def get(url: str, *, accept: str = "text/html,application/json,text/plain,*/*", max_bytes: int = MAX_BYTES,
        timeout: float = 15.0) -> tuple[int, str, str]:
    """(status, text, final url). Status 0 is "no answer": never an empty page."""
    token = CURRENT_TIER.set(SafetyTier.SAFE)
    try:
        for _ in range(5):
            host = urlsplit(url).hostname or ""
            if urlsplit(url).scheme not in ("http", "https") or not _public(host):
                return 0, "", url
            with _client().stream("GET", url, headers={"Accept": accept}, timeout=timeout) as response:
                if response.status_code in (301, 302, 303, 307, 308) and response.headers.get("location"):
                    url = urljoin(url, response.headers["location"])
                    continue
                body = bytearray()
                started = time.monotonic()
                for chunk in response.iter_bytes():
                    body += chunk
                    if len(body) >= max_bytes or time.monotonic() - started > timeout * 4:
                        break
                return response.status_code, bytes(body[:max_bytes]).decode("utf-8", "replace"), url
        return 0, "", url
    except (httpx.HTTPError, httpx.InvalidURL, OSError, ValueError):
        return 0, "", url
    finally:
        CURRENT_TIER.reset(token)


def get_json(url: str, *, retries: int = 4, wait: float = 20.0, timeout: float = 60.0):
    """A source API's answer, or None. A 429 or a cut connection is waited out, not read as "no data"."""
    for attempt in range(retries):
        status, text, _ = get(url, accept="application/json", max_bytes=60_000_000, timeout=timeout)
        if status == 200:
            try:
                return json.loads(text)
            except ValueError:
                return None
        if status not in (0, 429, 500, 502, 503, 504) or attempt == retries - 1:
            return None
        time.sleep(wait * (attempt + 1) if status == 429 else 3)
    return None


def folder():
    path = state_dir() / "scout"
    path.mkdir(parents=True, exist_ok=True)
    return path


def read_rows(name: str) -> list[dict]:
    path = folder() / name
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue  # a run killed mid-write leaves half a line
    return rows


_write_lock = threading.Lock()


def append_rows(name: str, rows: list[dict]) -> None:
    if not rows:
        return
    with _write_lock, (folder() / name).open("a", encoding="utf-8") as out:
        for row in rows:
            out.write(json.dumps(row, ensure_ascii=False) + "\n")


def write_rows(name: str, rows: list[dict]) -> None:
    (folder() / name).write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
