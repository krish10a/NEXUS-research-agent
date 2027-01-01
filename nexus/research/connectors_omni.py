"""Unblockable omnichannel discovery, agent-reach bridge & strict relevance filter (v5.1)."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

import feedparser
import httpx
import trafilatura
from ddgs import DDGS

from nexus.ingest.connectors.arxiv import fetch_arxiv_category
from nexus.ingest.connectors.rss import strip_html
from nexus.ingest.dedup import canonicalize_url, extract_root_domain
from nexus.ingest.http_safe import safe_fetch
from nexus.research.autonomous import (
    distill_keywords,
    extract_youtube_video_id,
    is_boilerplate_text,
)
from nexus.retrieval.embedder import get_default_embedder
from nexus.retrieval.hybrid import hybrid_search

_DOCTOR_CACHE: dict[str, Any] | None = None


@dataclass
class OmniSource:
    """Unified source discovered & read by any omnichannel connector."""

    source_id: str
    title: str
    url: str
    platform: str  # YouTube | Reddit | GitHub | X | arXiv | Substack | HN | Blog | Web | Library
    domain: str
    snippet: str
    full_text: str = ""
    read_mode: str = "snippet_only"
    published_at: str | None = None
    relevance_scope: str = "PRIMARY"  # "PRIMARY" | "BACKGROUND"
    metadata: dict[str, Any] = field(default_factory=dict)


def classify_platform(url: str, fallback: str = "Web") -> str:
    """Accurately classify platform strictly from canonical URL host."""
    low = (url or "").lower()
    if "youtube.com" in low or "youtu.be" in low:
        return "YouTube"
    if "reddit.com" in low or "redd.it" in low:
        return "Reddit"
    if "github.com" in low:
        return "GitHub"
    if "x.com/" in low or "twitter.com/" in low:
        return "X"
    if "arxiv.org" in low:
        return "arXiv"
    if "substack.com" in low:
        return "Substack"
    if "news.ycombinator.com" in low:
        return "HN"
    if any(tok in low for tok in ("medium.com", "dev.to", "hashnode.", "/blog")):
        return "Blog"
    return fallback


def filter_relevant_sources(
    sources: list[OmniSource],
    core_entities: list[str],
    *,
    topic_keywords: str = "",
) -> list[OmniSource]:
    """Hard relevance gate: drop off-topic filler when core_entities are specified."""
    norm_entities = [e.strip().lower() for e in core_entities if len(e.strip()) >= 2]
    norm_kw_tokens = [
        t for t in distill_keywords(topic_keywords, max_words=6).lower().split() if len(t) >= 3
    ]

    kept: list[OmniSource] = []
    for src in sources:
        src.platform = classify_platform(src.url, src.platform)
        channel = str(src.metadata.get("channel") or src.metadata.get("uploader") or "")
        haystack = " ".join(
            [src.title, src.url, channel, src.snippet, src.full_text[:4000]]
        ).lower()

        if norm_entities:
            matched_primary = any(ent in haystack for ent in norm_entities)
            if not matched_primary:
                continue  # DROP off-topic generic tutorial / unrelated thread!
            src.relevance_scope = "PRIMARY"
            kept.append(src)
        else:
            if norm_kw_tokens and not any(tok in haystack for tok in norm_kw_tokens):
                continue
            src.relevance_scope = "BACKGROUND"
            kept.append(src)
    return kept


_UNAVAILABLE_STATUSES = frozenset({"not_added", "needs_setup", "needs_login", "broken"})


def _parse_agent_reach_json(stdout: str) -> dict[str, Any] | None:
    raw = (stdout or "").strip()
    if not raw:
        return None
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except Exception:
        pass
    # Extract last valid top-level JSON object (preferring envelope with "ok").
    decoder = json.JSONDecoder()
    last_obj: dict[str, Any] | None = None
    idx = 0
    while idx < len(raw):
        brace = raw.find("{", idx)
        if brace == -1:
            break
        try:
            obj, end = decoder.raw_decode(raw[brace:])
            if isinstance(obj, dict) and ("ok" in obj or last_obj is None):
                last_obj = obj
            idx = brace + max(1, end)
        except Exception:
            idx = brace + 1
    return last_obj


def _resolve_agent_reach_bin() -> str | None:
    found = shutil.which("agent-reach")
    if found:
        return found
    win_candidate = Path.home() / ".local" / "bin" / "agent-reach.exe"
    if win_candidate.is_file():
        return str(win_candidate)
    return None


class AgentReachBridge:
    """Real subprocess bridge to installed `agent-reach` v1.6.3 CLI with hit tracking."""

    def __init__(self) -> None:
        self._bin = _resolve_agent_reach_bin()
        self.hits: int = 0
        self.channels_used: list[str] = []

    def _record_hit(self, channel: str) -> None:
        self.hits += 1
        if channel not in self.channels_used:
            self.channels_used.append(channel)

    @property
    def available(self) -> bool:
        return self._bin is not None

    def _run_json_sync(
        self, args: list[str], *, timeout_sec: float = 15.0
    ) -> dict[str, Any] | None:
        if not self._bin:
            return None
        bin_dir = str(Path(self._bin).parent)
        # Strip caller's uv/venv Python vars so agent-reach uses its own isolated tool runtime.
        env = {
            k: v
            for k, v in os.environ.items()
            if k not in ("VIRTUAL_ENV", "PYTHONHOME", "PYTHONPATH", "__PYVENV_LAUNCHER__")
        }
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["PATH"] = bin_dir + os.pathsep + env.get("PATH", "")
        try:
            proc = subprocess.run(
                [self._bin, *args],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                timeout=timeout_sec,
                check=False,
            )
            return _parse_agent_reach_json(proc.stdout)
        except Exception:
            return None

    async def doctor(self, *, force: bool = False) -> dict[str, Any]:
        """Inspect `agent-reach doctor` once per process and cache active channels."""
        global _DOCTOR_CACHE
        if _DOCTOR_CACHE is not None and not force:
            return _DOCTOR_CACHE
        if not self._bin:
            _DOCTOR_CACHE = {"installed": False, "version": None, "active_channels": []}
            return _DOCTOR_CACHE

        data = await asyncio.to_thread(self._run_json_sync, ["doctor"], timeout_sec=15.0)
        channels_raw = ((data or {}).get("result") or {}).get("channels") or []
        active = [
            str(c.get("channel"))
            for c in channels_raw
            if isinstance(c, dict) and str(c.get("status") or "") not in _UNAVAILABLE_STATUSES
        ]
        _DOCTOR_CACHE = {
            "installed": bool(data and data.get("ok")),
            "version": ((data or {}).get("result") or {}).get("version"),
            "active_channels": active,
        }
        return _DOCTOR_CACHE

    async def read_url(self, url: str, *, timeout_sec: float = 15.0) -> str | None:
        data = await asyncio.to_thread(
            self._run_json_sync, ["read", url], timeout_sec=timeout_sec
        )
        if not data or not data.get("ok"):
            return None
        items = data.get("items") or []
        if items and isinstance(items[0], dict):
            txt = str(
                items[0].get("content")
                or items[0].get("text")
                or items[0].get("markdown")
                or items[0].get("description")
                or ""
            )
            clean = strip_html(txt).strip()
            if len(clean) >= 120:
                self._record_hit(str(data.get("channel") or "web"))
                return clean[:14000]
        return None

    async def github_search(self, query: str, *, limit: int = 5) -> list[dict[str, Any]]:
        data = await asyncio.to_thread(
            self._run_json_sync,
            ["github", "search", query, "--limit", str(limit)],
            timeout_sec=15.0,
        )
        if not data or not data.get("ok"):
            return []
        items = [it for it in (data.get("items") or []) if isinstance(it, dict)]
        if items:
            self._record_hit("github")
        return items

    async def github_read(self, repo: str) -> str | None:
        data = await asyncio.to_thread(
            self._run_json_sync, ["github", "read", repo], timeout_sec=15.0
        )
        if not data or not data.get("ok"):
            return None
        items = data.get("items") or []
        if items and isinstance(items[0], dict):
            txt = str(items[0].get("readme") or items[0].get("content") or "")
            if txt:
                self._record_hit("github")
                return strip_html(txt)[:10000]
        return None

    async def youtube_search(self, query: str) -> list[dict[str, Any]]:
        data = await asyncio.to_thread(
            self._run_json_sync, ["youtube", "search", query], timeout_sec=15.0
        )
        if not data or not data.get("ok"):
            return []
        items = [it for it in (data.get("items") or []) if isinstance(it, dict)]
        if items:
            self._record_hit("youtube")
        return items

    async def youtube_subtitle(self, url: str, *, lang: str = "en") -> str | None:
        data = await asyncio.to_thread(
            self._run_json_sync,
            ["youtube", "subtitle", url, "--lang", lang],
            timeout_sec=15.0,
        )
        if not data or not data.get("ok"):
            return None
        items = data.get("items") or []
        if items and isinstance(items[0], dict):
            txt = str(
                items[0].get("subtitle")
                or items[0].get("text")
                or items[0].get("content")
                or ""
            )
            clean = " ".join(strip_html(txt).split())
            if len(clean) >= 80:
                self._record_hit("youtube")
                return clean[:18000]
        return None

    async def web_search(self, query: str, *, limit: int = 5) -> list[dict[str, Any]]:
        data = await asyncio.to_thread(
            self._run_json_sync,
            ["web", "search", query, "--limit", str(limit)],
            timeout_sec=15.0,
        )
        if not data or not data.get("ok"):
            return []
        items = [it for it in (data.get("items") or []) if isinstance(it, dict)]
        if items:
            self._record_hit("web")
        return items


class StealthPageReader:
    """4-tier reader: trafilatura -> curl_cffi TLS -> agent-reach read -> r.jina.ai."""

    def __init__(self, reach: AgentReachBridge | None = None) -> None:
        self._reach = reach or AgentReachBridge()

    async def read(self, src: OmniSource, sem: asyncio.Semaphore) -> OmniSource:
        src.platform = classify_platform(src.url, src.platform)
        if src.read_mode in ("library_verified", "youtube_transcript") and src.full_text:
            return src

        vid = extract_youtube_video_id(src.url)
        if vid is not None:
            return await _read_youtube_transcript(src, vid, sem, self._reach)

        async with sem:
            # Tier 1: Fast SSRF-safe httpx + trafilatura.
            try:
                res = await safe_fetch(src.url, timeout_sec=8.0)
                if res.status_code == 200 and res.content:
                    html_txt = res.content.decode("utf-8", errors="replace")
                    clean = strip_html(
                        trafilatura.extract(html_txt, include_tables=True, url=src.url) or ""
                    )
                    if len(clean) >= 400 and not is_boilerplate_text(clean):
                        src.full_text = clean[:14000]
                        src.read_mode = "full_page"
                        return src
            except Exception:
                pass

            # Tier 2: curl_cffi Chrome TLS impersonation for 403/429/Cloudflare sites.
            try:
                cffi_text = await asyncio.to_thread(_curl_cffi_fetch_sync, src.url)
                if cffi_text and len(cffi_text) >= 400 and not is_boilerplate_text(cffi_text):
                    src.full_text = cffi_text[:14000]
                    src.read_mode = "stealth_tls"
                    return src
            except Exception:
                pass

            # Tier 3: Real `agent-reach read <url>` CLI (routes via channel/Jina).
            if self._reach.available:
                ar_text = await self._reach.read_url(src.url, timeout_sec=12.0)
                if ar_text and len(ar_text) >= 400 and not is_boilerplate_text(ar_text):
                    src.full_text = ar_text[:14000]
                    src.read_mode = "agent_reach"
                    return src

            # Tier 4: Direct Jina Reader clean Markdown (optional JINA_API_KEY).
            try:
                headers: dict[str, str] = {}
                jina_key = os.getenv("JINA_API_KEY", "").strip()
                if jina_key:
                    headers["Authorization"] = f"Bearer {jina_key}"
                async with httpx.AsyncClient(timeout=12.0) as http:
                    jr = await http.get(f"https://r.jina.ai/{src.url}", headers=headers)
                    if jr.status_code == 200:
                        clean = strip_html(jr.text)
                        if len(clean) >= 400 and not is_boilerplate_text(clean):
                            src.full_text = clean[:14000]
                            src.read_mode = "jina_reader"
                            return src
            except Exception:
                pass

            src.full_text = src.full_text or src.snippet
            src.read_mode = "snippet_only"
            return src


def _curl_cffi_fetch_sync(url: str) -> str | None:
    try:
        from curl_cffi import requests as cffi_requests

        r = cffi_requests.get(url, impersonate="chrome", timeout=10)
        if r.status_code == 200 and r.text:
            clean = strip_html(trafilatura.extract(r.text, include_tables=True, url=url) or "")
            return clean if len(clean) >= 200 else None
    except Exception:
        return None
    return None


def _yt_transcript_sync(video_id: str) -> str | None:
    try:
        from youtube_transcript_api import YouTubeTranscriptApi

        ytt = YouTubeTranscriptApi()
        fetched = ytt.fetch(video_id)
        joined = " ".join(str(s.text) for s in fetched)
        clean = " ".join(joined.split())
        return clean[:18000] if len(clean) >= 80 else None
    except Exception:
        return None


async def _read_youtube_transcript(
    src: OmniSource,
    video_id: str,
    sem: asyncio.Semaphore,
    reach: AgentReachBridge,
) -> OmniSource:
    async with sem:
        transcript = await asyncio.to_thread(_yt_transcript_sync, video_id)
        if transcript and not is_boilerplate_text(transcript):
            src.full_text = transcript
            src.read_mode = "youtube_transcript"
            return src
        if reach.available:
            ar_sub = await reach.youtube_subtitle(src.url, lang="en")
            if ar_sub and not is_boilerplate_text(ar_sub):
                src.full_text = ar_sub
                src.read_mode = "agent_reach_subtitle"
                return src
        src.full_text = f"{src.title}. {src.snippet}".strip()
        src.read_mode = "YouTube · summary only"
        return src


def _yt_dlp_search_sync(query: str, max_results: int = 18) -> list[OmniSource]:
    out: list[OmniSource] = []
    try:
        import yt_dlp

        opts = {
            "quiet": True,
            "no_warnings": True,
            "extract_flat": True,
            "skip_download": True,
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"ytsearch{max_results}:{query}", download=False)
            for entry in (info or {}).get("entries") or []:
                if not isinstance(entry, dict):
                    continue
                dur = float(entry.get("duration") or 0.0)
                if 0 < dur < 90:
                    continue
                vid = str(entry.get("id") or "").strip()
                title = strip_html(str(entry.get("title") or "").strip())
                if not vid or not title:
                    continue
                url = f"https://www.youtube.com/watch?v={vid}"
                desc = strip_html(str(entry.get("description") or "").strip())
                channel = strip_html(
                    str(entry.get("channel") or entry.get("uploader") or "").strip()
                )
                out.append(
                    OmniSource(
                        source_id=f"yt:{vid}",
                        title=title,
                        url=url,
                        platform="YouTube",
                        domain="youtube.com",
                        snippet=desc or title,
                        metadata={
                            "video_id": vid,
                            "duration": dur,
                            "view_count": int(entry.get("view_count") or 0),
                            "channel": channel,
                        },
                    )
                )
    except Exception:
        pass
    return out


async def discover_youtube_dynamic(
    queries: list[str],
    *,
    max_videos: int = 12,
    core_entities: list[str] | None = None,
) -> list[OmniSource]:
    """Discover up to max_videos relevant non-Short YouTube videos anchored to core_entities."""
    seen: set[str] = set()
    candidates: list[OmniSource] = []

    tasks = [
        asyncio.to_thread(_yt_dlp_search_sync, distill_keywords(q, max_words=7), 15)
        for q in queries[:3]
    ]
    groups = await asyncio.gather(*tasks, return_exceptions=True)
    for g in groups:
        if isinstance(g, list):
            for src in g:
                vid = str(src.metadata.get("video_id") or src.url)
                if vid not in seen:
                    seen.add(vid)
                    candidates.append(src)

    if len(candidates) < 4 and queries:
        def _ddgs_vids() -> list[OmniSource]:
            res: list[OmniSource] = []
            try:
                with DDGS() as ddgs:
                    for r in ddgs.videos(distill_keywords(queries[0], max_words=6), max_results=10):
                        u = str(r.get("content") or r.get("url") or "").strip()
                        t = strip_html(str(r.get("title") or "").strip())
                        d = strip_html(str(r.get("description") or "").strip())
                        vid = extract_youtube_video_id(u) or u
                        if u and t and vid not in seen:
                            seen.add(vid)
                            res.append(
                                OmniSource(
                                    source_id=f"yt:{vid}",
                                    title=t,
                                    url=canonicalize_url(u),
                                    platform="YouTube",
                                    domain="youtube.com",
                                    snippet=d or t,
                                    metadata={"video_id": vid},
                                )
                            )
            except Exception:
                pass
            return res

        candidates.extend(await asyncio.to_thread(_ddgs_vids))

    if core_entities:
        candidates = filter_relevant_sources(candidates, core_entities)

    candidates.sort(key=lambda s: int(s.metadata.get("view_count") or 0), reverse=True)
    return candidates[:max_videos]


async def discover_reddit_deep(query: str, *, max_threads: int = 4) -> list[OmniSource]:
    """Search Reddit threads and pull top highest-upvoted comments verbatim."""
    kw = distill_keywords(query, max_words=5)
    out: list[OmniSource] = []
    headers = {"User-Agent": "NEXUS/5.1 research-agent"}

    try:
        async with httpx.AsyncClient(timeout=10.0, headers=headers) as http:
            r = await http.get(
                "https://www.reddit.com/search.json",
                params={"q": kw, "limit": max_threads, "sort": "relevance"},
            )
            if r.status_code == 200:
                children = (r.json().get("data") or {}).get("children") or []
                for ch in children[:max_threads]:
                    d = ch.get("data") or {}
                    permalink = str(d.get("permalink") or "")
                    title = strip_html(str(d.get("title") or ""))
                    selftext = strip_html(str(d.get("selftext") or ""))
                    if not permalink or not title:
                        continue
                    url = f"https://www.reddit.com{permalink}"
                    comments_text: list[str] = []
                    try:
                        cr = await http.get(
                            f"https://www.reddit.com{permalink}.json",
                            params={"limit": 12, "sort": "top"},
                        )
                        if (
                            cr.status_code == 200
                            and isinstance(cr.json(), list)
                            and len(cr.json()) > 1
                        ):
                            c_items = (cr.json()[1].get("data") or {}).get("children") or []
                            for ci in c_items[:10]:
                                body = strip_html(str((ci.get("data") or {}).get("body") or ""))
                                if body and body not in ("[deleted]", "[removed]"):
                                    comments_text.append(body[:500])
                    except Exception:
                        pass
                    full = f"{title}\n{selftext}\n\nTop Comments:\n" + "\n- ".join(comments_text)
                    out.append(
                        OmniSource(
                            source_id=f"reddit:{d.get('id', len(out))}",
                            title=title,
                            url=canonicalize_url(url),
                            platform="Reddit",
                            domain="reddit.com",
                            snippet=(selftext or title)[:300],
                            full_text=full[:12000],
                            read_mode="reddit_with_comments" if comments_text else "snippet_only",
                        )
                    )
    except Exception:
        pass

    if not out:
        def _ddgs_reddit() -> list[OmniSource]:
            res: list[OmniSource] = []
            try:
                with DDGS() as ddgs:
                    q = f"site:reddit.com {kw}"
                    for i, r in enumerate(ddgs.text(q, max_results=max_threads)):
                        u = str(r.get("href") or "").strip()
                        t = strip_html(str(r.get("title") or "").strip())
                        b = strip_html(str(r.get("body") or "").strip())
                        if u and t:
                            res.append(
                                OmniSource(
                                    source_id=f"reddit:ddg:{i}",
                                    title=t,
                                    url=canonicalize_url(u),
                                    platform="Reddit",
                                    domain="reddit.com",
                                    snippet=b,
                                    full_text=b,
                                )
                            )
            except Exception:
                pass
            return res

        out.extend(await asyncio.to_thread(_ddgs_reddit))
    return out


async def discover_web_omni(
    query: str,
    *,
    max_items: int = 8,
    reach: AgentReachBridge | None = None,
) -> list[OmniSource]:
    kw = distill_keywords(query, max_words=6)
    out: list[OmniSource] = []

    # Use live Agent-Reach Exa web search first when available.
    bridge = reach or AgentReachBridge()
    if bridge.available:
        ar_items = await bridge.web_search(kw, limit=min(5, max_items))
        for i, it in enumerate(ar_items):
            u = str(it.get("url") or "").strip()
            t = strip_html(str(it.get("title") or "").strip())
            s = strip_html(
                str(it.get("snippet") or it.get("description") or it.get("content") or "")
            )
            if u and t:
                canon = canonicalize_url(u)
                out.append(
                    OmniSource(
                        source_id=f"arweb:{i}:{hash(canon) & 0xFFFF}",
                        title=t,
                        url=canon,
                        platform=classify_platform(canon, "Web"),
                        domain=extract_root_domain(canon),
                        snippet=s[:300],
                    )
                )

    def _ddgs_multi() -> list[OmniSource]:
        res: list[OmniSource] = []
        try:
            with DDGS() as ddgs:
                for i, r in enumerate(ddgs.text(kw, max_results=max_items)):
                    u = str(r.get("href") or "").strip()
                    t = strip_html(str(r.get("title") or "").strip())
                    b = strip_html(str(r.get("body") or "").strip())
                    if u and t and not is_boilerplate_text(b):
                        canon = canonicalize_url(u)
                        res.append(
                            OmniSource(
                                source_id=f"web:{i}:{hash(canon) & 0xFFFF}",
                                title=t,
                                url=canon,
                                platform=classify_platform(canon, "Web"),
                                domain=extract_root_domain(canon),
                                snippet=b,
                            )
                        )
        except Exception:
            pass
        return res

    out.extend(await asyncio.to_thread(_ddgs_multi))

    # Supplement via Google News RSS.
    try:
        rss_url = f"https://news.google.com/rss/search?q={quote_plus(kw)}&hl=en-US&gl=US&ceid=US:en"
        res = await safe_fetch(rss_url, timeout_sec=8.0)
        if res.status_code == 200 and res.content:
            parsed = feedparser.parse(res.content)
            for i, entry in enumerate(parsed.entries[:4]):
                u = str(entry.get("link") or "").strip()
                t = strip_html(str(entry.get("title") or "").strip())
                s = strip_html(str(entry.get("summary") or "").strip())
                if u and t:
                    canon = canonicalize_url(u)
                    out.append(
                        OmniSource(
                            source_id=f"news:{i}:{hash(canon) & 0xFFFF}",
                            title=t,
                            url=canon,
                            platform=classify_platform(canon, "Web"),
                            domain=extract_root_domain(canon),
                            snippet=s,
                            published_at=str(entry.get("published") or "") or None,
                        )
                    )
    except Exception:
        pass
    return out[:max_items]


async def discover_social_podcasts(query: str, *, max_items: int = 5) -> list[OmniSource]:
    kw = distill_keywords(query, max_words=5)

    def _run() -> list[OmniSource]:
        res: list[OmniSource] = []
        dorks = [
            f"(site:x.com OR site:twitter.com OR site:substack.com OR site:medium.com) {kw}",
            f"{kw} podcast transcript OR interview",
        ]
        try:
            with DDGS() as ddgs:
                for d_idx, dork in enumerate(dorks):
                    for i, r in enumerate(ddgs.text(dork, max_results=3)):
                        u = str(r.get("href") or "").strip()
                        t = strip_html(str(r.get("title") or "").strip())
                        b = strip_html(str(r.get("body") or "").strip())
                        if u and t:
                            canon = canonicalize_url(u)
                            res.append(
                                OmniSource(
                                    source_id=f"social:{d_idx}:{i}",
                                    title=t,
                                    url=canon,
                                    platform=classify_platform(canon, "X"),
                                    domain=extract_root_domain(canon),
                                    snippet=b,
                                )
                            )
        except Exception:
            pass
        return res[:max_items]

    return await asyncio.to_thread(_run)


async def discover_hn_with_comments(query: str, *, max_stories: int = 4) -> list[OmniSource]:
    kw = distill_keywords(query, max_words=5)
    out: list[OmniSource] = []
    try:
        async with httpx.AsyncClient(timeout=8.0) as http:
            r = await http.get(
                "https://hn.algolia.com/api/v1/search",
                params={"query": kw, "tags": "story", "hitsPerPage": max_stories},
            )
            if r.status_code == 200:
                for hit in r.json().get("hits", []):
                    oid = str(hit.get("objectID") or "").strip()
                    title = strip_html(str(hit.get("title") or "").strip())
                    url = str(hit.get("url") or f"https://news.ycombinator.com/item?id={oid}")
                    text = strip_html(str(hit.get("story_text") or title))
                    comments: list[str] = []
                    try:
                        cr = await http.get(f"https://hn.algolia.com/api/v1/items/{oid}")
                        if cr.status_code == 200:
                            for ch in (cr.json().get("children") or [])[:8]:
                                ct = strip_html(str(ch.get("text") or ""))
                                if ct:
                                    comments.append(ct[:400])
                    except Exception:
                        pass
                    full = f"{title}\n{text}\n\nHN Comments:\n" + "\n- ".join(comments)
                    if title:
                        canon = canonicalize_url(url)
                        out.append(
                            OmniSource(
                                source_id=f"hn:{oid}",
                                title=title,
                                url=canon,
                                platform="HN",
                                domain=extract_root_domain(canon),
                                snippet=text[:300],
                                full_text=full[:10000],
                                read_mode="hn_with_comments" if comments else "snippet_only",
                            )
                        )
    except Exception:
        pass
    return out


async def discover_github_repos(
    query: str,
    *,
    max_repos: int = 4,
    reach: AgentReachBridge | None = None,
) -> list[OmniSource]:
    kw = distill_keywords(query, max_words=5)
    out: list[OmniSource] = []
    bridge = reach or AgentReachBridge()

    if bridge.available:
        items = await bridge.github_search(kw, limit=max_repos)
        for it in items[:max_repos]:
            url = str(it.get("url") or "").strip()
            title = str(it.get("name") or it.get("title") or "").strip()
            desc = strip_html(str(it.get("description") or "").strip())
            if url and title:
                out.append(
                    OmniSource(
                        source_id=f"gh:{title}",
                        title=title,
                        url=canonicalize_url(url),
                        platform="GitHub",
                        domain="github.com",
                        snippet=desc or title,
                        full_text=f"{title}: {desc}",
                        read_mode="agent_reach_github",
                    )
                )
        if out:
            return out

    headers = {"Accept": "application/vnd.github+json"}
    pat = os.getenv("GITHUB_PAT", "").strip()
    if pat:
        headers["Authorization"] = f"Bearer {pat}"
    try:
        async with httpx.AsyncClient(timeout=8.0, headers=headers) as http:
            r = await http.get(
                "https://api.github.com/search/repositories",
                params={"q": kw, "sort": "stars", "per_page": max_repos},
            )
            if r.status_code == 200:
                for repo in r.json().get("items", []):
                    full_name = str(repo.get("full_name") or "")
                    url = str(repo.get("html_url") or "")
                    desc = strip_html(str(repo.get("description") or ""))
                    stars = int(repo.get("stargazers_count") or 0)
                    if full_name and url:
                        out.append(
                            OmniSource(
                                source_id=f"gh:{full_name}",
                                title=f"{full_name} ({stars} stars)",
                                url=canonicalize_url(url),
                                platform="GitHub",
                                domain="github.com",
                                snippet=desc or full_name,
                                full_text=f"{full_name} ({stars} stars): {desc}",
                                read_mode="github_meta",
                            )
                        )
    except Exception:
        pass
    return out


async def discover_arxiv_papers(query: str, *, max_papers: int = 3) -> list[OmniSource]:
    kw = distill_keywords(query, max_words=5)
    out: list[OmniSource] = []
    try:
        items = await fetch_arxiv_category("cs.AI", max_results=20)
        tokens = [t for t in kw.lower().split() if len(t) >= 3]
        for it in items:
            hay = f"{it.title} {it.body_text}".lower()
            if tokens and not any(t in hay for t in tokens):
                continue
            out.append(
                OmniSource(
                    source_id=f"arxiv:{it.canonical_url}",
                    title=strip_html(it.title),
                    url=canonicalize_url(it.canonical_url),
                    platform="arXiv",
                    domain="arxiv.org",
                    snippet=strip_html(it.body_text)[:300],
                    full_text=strip_html(it.body_text)[:6000],
                    read_mode="arxiv_abstract",
                )
            )
            if len(out) >= max_papers:
                break
    except Exception:
        pass
    return out


async def discover_local_library(
    pool: Any,
    tenant_id: Any,
    query: str,
    *,
    top_k: int = 4,
) -> list[OmniSource]:
    if pool is None:
        return []
    out: list[OmniSource] = []
    try:
        embedder = get_default_embedder()
        use_lexical = type(embedder).__name__ == "HashEmbedder"
        q_vec = None if use_lexical else embedder.embed([query])[0]
        hits = await hybrid_search(
            pool,
            tenant_id,
            query,
            q_vec,
            top_k=top_k,
            rerank=False,
            lexical_only=use_lexical,
        )
        for h in hits:
            u = canonicalize_url(h.source_url or "")
            if not u:
                continue
            out.append(
                OmniSource(
                    source_id=f"lib:{h.chunk_id}",
                    title=h.source_title or "Saved Library Source",
                    url=u,
                    platform=classify_platform(u, "Library"),
                    domain=h.root_domain or extract_root_domain(u),
                    snippet=h.text_content[:260],
                    full_text=h.text_content,
                    read_mode="library_verified",
                    published_at=h.published_at,
                )
            )
    except Exception:
        pass
    return out
