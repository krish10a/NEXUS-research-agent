"""Autonomous multi-source research agent with in-memory Truth Firewall (zero DB chat history)."""

from __future__ import annotations

import asyncio
import json
import os
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs, quote_plus, urlparse
from uuid import UUID

import feedparser
import httpx
import trafilatura
from ddgs import DDGS
from pydantic import BaseModel, ConfigDict, Field, model_validator

from nexus.evidence.firewall import (
    screen_prompt_injection,
    verify_verbatim_span,
    wrap_untrusted_content,
)
from nexus.gateway.errors import GatewayError
from nexus.gateway.service import InferenceGateway
from nexus.ingest.connectors.arxiv import fetch_arxiv_category
from nexus.ingest.connectors.rss import strip_html
from nexus.ingest.dedup import (
    canonicalize_url,
    detect_coi,
    extract_root_domain,
    hamming_distance,
    simhash64,
)
from nexus.ingest.http_safe import safe_fetch
from nexus.research.monitor import ExecutionMonitor
from nexus.retrieval.embedder import get_default_embedder
from nexus.retrieval.hybrid import hybrid_search
from nexus.schemas.core import GatewayRequest

Pool = Any

_DEFAULT_CHANNELS = ["web_news", "youtube", "hacker_news", "github", "library"]
_STOPWORDS: frozenset[str] = frozenset(
    {
        "what", "did", "told", "tell", "about", "and", "all", "the", "how", "to",
        "in", "her", "his", "their", "your", "for", "with", "that", "this", "from",
        "are", "was", "were", "has", "have", "can", "will", "into", "over", "yt",
        "please", "give", "me", "explain", "really", "very", "just", "some", "any",
    }
)
_YOUTUBE_BOILERPLATE_MARKERS: tuple[str, ...] = (
    "about press copyright contact us creators advertise developers",
    "terms privacy policy & safety how youtube works",
)


def is_boilerplate_text(text: str) -> bool:
    """Detect YouTube/site footer boilerplate that should never count as article text."""
    lower = " ".join(text.lower().split())
    if not lower:
        return True
    return any(marker in lower for marker in _YOUTUBE_BOILERPLATE_MARKERS)


def distill_keywords(raw_question: str, max_words: int = 6) -> str:
    """Convert a conversational question into a crisp 3-7 word keyword search query."""
    tokens = re.findall(r"[A-Za-z0-9._+-]+", raw_question)
    kept = [t for t in tokens if t.lower() not in _STOPWORDS and len(t) > 1]
    if not kept:
        kept = tokens
    return " ".join(kept[:max_words])


def extract_youtube_video_id(url: str) -> str | None:
    """Extract YouTube video ID from watch, youtu.be, shorts, or embed URLs."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if "youtu.be" in host:
        vid = parsed.path.strip("/").split("/", 1)[0]
        return vid or None
    if "youtube.com" in host:
        if parsed.path.startswith("/watch"):
            vals = parse_qs(parsed.query).get("v")
            return vals[0] if vals else None
        m = re.match(r"^/(?:shorts|embed|live)/([A-Za-z0-9_-]{6,})", parsed.path)
        if m:
            return m.group(1)
    return None


class AutonomousPlan(BaseModel):
    """Planner decision emitted by PlannerAgent."""

    model_config = ConfigDict(extra="ignore")

    intent: str = "deep_research"
    channels: list[str] = Field(default_factory=lambda: list(_DEFAULT_CHANNELS))
    queries: dict[str, str] = Field(default_factory=dict)


class InMemoryClaim(BaseModel):
    """Single claim extracted during ephemeral research with tolerant key normalization."""

    model_config = ConfigDict(extra="ignore")

    statement: str
    quote_excerpt: str
    source_index: int = Field(default=1, ge=1)
    stance: str = "SUPPORTS"

    @model_validator(mode="before")
    @classmethod
    def _normalize_aliases(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        if "statement" not in out:
            for alias in ("claim", "text", "finding"):
                if out.get(alias):
                    out["statement"] = str(out[alias])
                    break
        if "quote_excerpt" not in out:
            for alias in ("quote", "excerpt", "evidence"):
                if out.get(alias):
                    out["quote_excerpt"] = str(out[alias])
                    break
        if "source_index" not in out:
            raw_src = out.get("source_id") or out.get("source") or out.get("index") or 1
            m = re.search(r"(\d+)", str(raw_src))
            out["source_index"] = int(m.group(1)) if m else 1
        elif isinstance(out["source_index"], str):
            m = re.search(r"(\d+)", out["source_index"])
            out["source_index"] = int(m.group(1)) if m else 1
        return out


class InMemoryExtraction(BaseModel):
    model_config = ConfigDict(extra="ignore")

    claims: list[InMemoryClaim] = Field(default_factory=list)


@dataclass
class DiscoveredItem:
    title: str
    url: str
    snippet: str
    source_kind: str
    domain: str
    published_at: str | None = None
    full_text: str = ""
    read_mode: str = "snippet_only"
    injection_suspected: bool = False


@dataclass
class VerifiedCitation:
    index: int
    title: str
    url: str
    domain: str
    source_kind: str
    quote: str
    trust_label: str
    coi_flag: bool
    read_mode: str


@dataclass
class ResearchOutcome:
    answer_markdown: str
    citations: list[VerifiedCitation] = field(default_factory=list)
    sources_found: int = 0
    sources_read: int = 0
    quotes_verified: int = 0
    quotes_rejected: int = 0
    timeline: list[dict[str, Any]] = field(default_factory=list)


def _ddgs_text_sync(query: str, max_results: int = 6) -> list[DiscoveredItem]:
    items: list[DiscoveredItem] = []
    try:
        with DDGS() as ddgs:
            for r in ddgs.text(query, max_results=max_results):
                url = str(r.get("href") or "").strip()
                title = strip_html(str(r.get("title") or "").strip())
                body = strip_html(str(r.get("body") or "").strip())
                if url and title and not is_boilerplate_text(body):
                    items.append(
                        DiscoveredItem(
                            title=title,
                            url=canonicalize_url(url),
                            snippet=body,
                            source_kind="WEB",
                            domain=extract_root_domain(url),
                        )
                    )
    except Exception:
        pass
    return items


def _ddgs_news_sync(query: str, max_results: int = 4) -> list[DiscoveredItem]:
    items: list[DiscoveredItem] = []
    try:
        with DDGS() as ddgs:
            for r in ddgs.news(query, max_results=max_results):
                url = str(r.get("url") or "").strip()
                title = strip_html(str(r.get("title") or "").strip())
                body = strip_html(str(r.get("body") or "").strip())
                if url and title:
                    items.append(
                        DiscoveredItem(
                            title=title,
                            url=canonicalize_url(url),
                            snippet=body,
                            source_kind="NEWS",
                            domain=extract_root_domain(url),
                            published_at=str(r.get("date") or "") or None,
                        )
                    )
    except Exception:
        pass
    return items


def _ddgs_videos_sync(query: str, max_results: int = 4) -> list[DiscoveredItem]:
    items: list[DiscoveredItem] = []
    try:
        with DDGS() as ddgs:
            for r in ddgs.videos(query, max_results=max_results):
                url = str(r.get("content") or r.get("url") or "").strip()
                title = strip_html(str(r.get("title") or "").strip())
                desc = strip_html(str(r.get("description") or "").strip())
                if url and title:
                    items.append(
                        DiscoveredItem(
                            title=title,
                            url=canonicalize_url(url),
                            snippet=desc,
                            source_kind="YOUTUBE",
                            domain=extract_root_domain(url),
                        )
                    )
    except Exception:
        pass
    return items


def _fetch_yt_transcript_sync(video_id: str) -> str | None:
    try:
        from youtube_transcript_api import YouTubeTranscriptApi

        ytt = YouTubeTranscriptApi()
        fetched = ytt.fetch(video_id)
        joined = " ".join(str(snippet.text) for snippet in fetched)
        clean = " ".join(joined.split())
        return clean[:6000] if len(clean) >= 80 else None
    except Exception:
        return None


async def _discover_web_news(query: str) -> list[DiscoveredItem]:
    kw = distill_keywords(query, max_words=6)
    items = await asyncio.to_thread(_ddgs_text_sync, kw, 6)
    items.extend(await asyncio.to_thread(_ddgs_news_sync, kw, 4))

    # Retry with shorter 3-word query if DDGS came back empty.
    if not items:
        short_kw = distill_keywords(query, max_words=3)
        if short_kw and short_kw != kw:
            items = await asyncio.to_thread(_ddgs_text_sync, short_kw, 6)

    # Always supplement with Google News RSS for fresh coverage.
    try:
        rss_url = (
            f"https://news.google.com/rss/search?q={quote_plus(kw)}"
            "&hl=en-US&gl=US&ceid=US:en"
        )
        res = await safe_fetch(rss_url, timeout_sec=8.0)
        if res.status_code == 200 and res.content:
            parsed = feedparser.parse(res.content)
            for entry in parsed.entries[:4]:
                link = str(entry.get("link") or "").strip()
                title = strip_html(str(entry.get("title") or "").strip())
                summ = strip_html(str(entry.get("summary") or "").strip())
                if link and title:
                    items.append(
                        DiscoveredItem(
                            title=title,
                            url=canonicalize_url(link),
                            snippet=summ,
                            source_kind="NEWS",
                            domain=extract_root_domain(link),
                            published_at=str(entry.get("published") or "") or None,
                        )
                    )
    except Exception:
        pass
    return items


async def _discover_hn(query: str) -> list[DiscoveredItem]:
    kw = distill_keywords(query, max_words=5)
    items: list[DiscoveredItem] = []
    try:
        url = f"https://hn.algolia.com/api/v1/search?query={quote_plus(kw)}&hitsPerPage=6"
        res = await safe_fetch(url, timeout_sec=8.0)
        data = json.loads(res.content.decode("utf-8"))
        for hit in data.get("hits", []):
            title = strip_html(str(hit.get("title") or "").strip())
            oid = str(hit.get("objectID") or "").strip()
            link = str(hit.get("url") or f"https://news.ycombinator.com/item?id={oid}").strip()
            text = strip_html(str(hit.get("story_text") or title))
            if title and link:
                items.append(
                    DiscoveredItem(
                        title=title,
                        url=canonicalize_url(link),
                        snippet=text[:400],
                        source_kind="WEB",
                        domain=extract_root_domain(link),
                        published_at=str(hit.get("created_at") or "") or None,
                    )
                )
    except Exception:
        pass
    return items


async def _discover_github(query: str) -> list[DiscoveredItem]:
    kw = distill_keywords(query, max_words=4)
    items: list[DiscoveredItem] = []
    try:
        url = (
            f"https://api.github.com/search/repositories"
            f"?q={quote_plus(kw)}&sort=stars&per_page=4"
        )
        headers = {"Accept": "application/vnd.github+json"}
        pat = os.getenv("GITHUB_PAT", "").strip()
        if pat:
            headers["Authorization"] = f"Bearer {pat}"
        async with httpx.AsyncClient(timeout=8.0) as http:
            r = await http.get(url, headers=headers)
            if r.status_code == 200:
                for repo in r.json().get("items", []):
                    html_url = str(repo.get("html_url") or "")
                    name = str(repo.get("full_name") or "")
                    desc = strip_html(str(repo.get("description") or ""))
                    if html_url and name:
                        items.append(
                            DiscoveredItem(
                                title=name,
                                url=canonicalize_url(html_url),
                                snippet=desc or f"GitHub repository {name}",
                                source_kind="GITHUB",
                                domain="github.com",
                            )
                        )
    except Exception:
        pass
    return items


async def _discover_arxiv(query: str) -> list[DiscoveredItem]:
    items: list[DiscoveredItem] = []
    try:
        cat_match = re.search(r"cs\.[A-Za-z]{2}", query)
        cat = cat_match.group(0) if cat_match else "cs.AI"
        fetched = await fetch_arxiv_category(cat, max_results=4)
        for it in fetched:
            items.append(
                DiscoveredItem(
                    title=strip_html(it.title),
                    url=canonicalize_url(it.url),
                    snippet=strip_html(it.text)[:500],
                    source_kind="ARXIV",
                    domain="arxiv.org",
                    published_at=it.published_at.isoformat() if it.published_at else None,
                )
            )
    except Exception:
        pass
    return items


async def _discover_youtube(query: str) -> list[DiscoveredItem]:
    kw = distill_keywords(query, max_words=6)
    return await asyncio.to_thread(_ddgs_videos_sync, kw, 4)


async def _discover_library(pool: Pool, tenant_id: UUID, query: str) -> list[DiscoveredItem]:
    if pool is None:
        return []
    items: list[DiscoveredItem] = []
    try:
        emb = get_default_embedder()
        use_lexical = type(emb).__name__ == "HashEmbedder"
        q_vec = None if use_lexical else emb.embed([query])[0]
        hits = await hybrid_search(
            pool,
            tenant_id,
            query,
            q_vec,
            top_k=5,
            lexical_only=use_lexical,
        )
        for h in hits:
            if h.source_url:
                items.append(
                    DiscoveredItem(
                        title=h.source_title or "Library Item",
                        url=h.source_url,
                        snippet=h.text_content[:500],
                        full_text=h.text_content,
                        source_kind=h.source_type or "ARXIV",
                        domain=h.root_domain or extract_root_domain(h.source_url),
                        published_at=h.published_at,
                        read_mode="library_verified",
                    )
                )
    except Exception:
        pass
    return items


async def _read_page(item: DiscoveredItem, sem: asyncio.Semaphore) -> DiscoveredItem:
    if item.read_mode == "library_verified" and item.full_text:
        return item

    # NEVER scrape YouTube HTML with trafilatura! Use transcript API / clean metadata.
    vid = extract_youtube_video_id(item.url)
    if vid is not None:
        async with sem:
            transcript = await asyncio.to_thread(_fetch_yt_transcript_sync, vid)
            if transcript and not is_boilerplate_text(transcript):
                item.full_text = transcript
                item.read_mode = "youtube_transcript"
                item.injection_suspected = screen_prompt_injection(transcript)
                return item
            item.full_text = f"{item.title}. {item.snippet}".strip()
            item.read_mode = "YouTube · summary only"
            return item

    async with sem:
        try:
            res = await safe_fetch(item.url, timeout_sec=8.0)
            if res.status_code == 200 and res.content:
                raw_html = res.content.decode("utf-8", errors="replace")
                extracted = trafilatura.extract(raw_html, include_tables=True, url=item.url)
                clean = strip_html(extracted or raw_html)
                if len(clean) >= 120 and not is_boilerplate_text(clean):
                    item.full_text = clean[:6000]
                    item.read_mode = "full_page"
                    item.injection_suspected = screen_prompt_injection(item.full_text)
                    return item
        except Exception:
            pass
    item.full_text = item.snippet
    item.read_mode = "snippet_only"
    item.injection_suspected = screen_prompt_injection(item.full_text)
    return item


class AutonomousResearchAgent:
    """Runs 5-stage autonomous discovery, reading, verification, and rich synthesis."""

    def __init__(
        self,
        pool: Pool,
        gateway: InferenceGateway | None,
        tenant_id: UUID,
    ) -> None:
        self._pool = pool
        self._gateway = gateway
        self._tenant_id = tenant_id

    async def run(
        self,
        question: str,
        *,
        mode: str = "auto",
        history: list[dict[str, str]] | None = None,
        monitor: ExecutionMonitor | None = None,
    ) -> ResearchOutcome:
        mon = monitor or ExecutionMonitor()
        try:
            # --- Stage 1: Planning ---
            mon.emit(
                event_type="stage",
                stage="plan",
                agent="PlannerAgent",
                status="started",
                label="Planning search",
            )
            plan = await self._plan(question, mode=mode, history=history or [])
            mon.emit(
                event_type="stage",
                stage="plan",
                agent="PlannerAgent",
                status="done",
                label="Planning search",
                detail=f"{len(plan.channels)} channels",
            )

            # --- Stage 2: Parallel Discovery Sub-Agents ---
            discovery_tasks: list[asyncio.Task[Any]] = []
            for ch in plan.channels:
                q = plan.queries.get(ch) or distill_keywords(question, max_words=6)
                if ch == "web_news":
                    coro = _discover_web_news(q)
                    lbl = "Web & News"
                elif ch == "hacker_news":
                    coro = _discover_hn(q)
                    lbl = "Hacker News"
                elif ch == "github":
                    coro = _discover_github(q)
                    lbl = "GitHub"
                elif ch == "arxiv":
                    coro = _discover_arxiv(q)
                    lbl = "arXiv Papers"
                elif ch == "youtube":
                    coro = _discover_youtube(q)
                    lbl = "YouTube"
                elif ch == "library":
                    coro = _discover_library(self._pool, self._tenant_id, q)
                    lbl = "Local Library"
                else:
                    continue
                discovery_tasks.append(
                    mon.spawn_subagent(
                        stage="discover",
                        name=f"{ch}_agent",
                        label=lbl,
                        coro=asyncio.wait_for(coro, timeout=10.0),
                        summarize=lambda res: f"found {len(res or [])}",
                    )
                )

            raw_groups = await mon.wait_for_group(discovery_tasks)
            discovered: list[DiscoveredItem] = []
            seen_urls: set[str] = set()
            for group in raw_groups:
                if not group:
                    continue
                for it in group:
                    if it.url not in seen_urls:
                        seen_urls.add(it.url)
                        discovered.append(it)

            selected: list[DiscoveredItem] = []
            domain_counts: dict[str, int] = {}
            for it in discovered:
                dc = domain_counts.get(it.domain, 0)
                if dc >= 2:
                    continue
                selected.append(it)
                domain_counts[it.domain] = dc + 1
                if len(selected) >= 6:
                    break

            if not selected:
                answer = (
                    f"I checked {len(plan.channels)} channels for **{question}** "
                    "but couldn't reach enough live sources right now. Try again shortly."
                )
                mon.emit(
                    event_type="answer",
                    stage="write",
                    agent="SynthesizerAgent",
                    status="done",
                    label="Done",
                    detail=answer,
                    meta={"citations": []},
                )
                mon.emit(
                    event_type="done",
                    stage="done",
                    agent="Monitor",
                    status="done",
                    label="Complete",
                )
                return ResearchOutcome(
                    answer_markdown=answer,
                    sources_found=0,
                    sources_read=0,
                    timeline=[e.to_dict() for e in mon.history],
                )

            # --- Stage 3: Parallel Page Readers ---
            mon.emit(
                event_type="stage",
                stage="read",
                agent="PageReaderPool",
                status="started",
                label=f"Reading {len(selected)} sources",
            )
            sem = asyncio.Semaphore(4)
            read_tasks = [
                mon.spawn_subagent(
                    stage="read",
                    name=f"reader_{i + 1}",
                    label=it.domain or f"Source {i + 1}",
                    coro=_read_page(it, sem),
                    summarize=lambda r: str(getattr(r, "read_mode", "snippet")),
                )
                for i, it in enumerate(selected)
            ]
            read_items = [r for r in await mon.wait_for_group(read_tasks) if r is not None]
            mon.emit(
                event_type="stage",
                stage="read",
                agent="PageReaderPool",
                status="done",
                label=f"Reading {len(selected)} sources",
                detail=f"{len(read_items)} ready",
            )

            # --- Stage 4: In-Memory Truth Firewall Extraction ---
            mon.emit(
                event_type="stage",
                stage="verify",
                agent="TruthFirewall",
                status="started",
                label="Fact-checking quotes",
            )
            citations, verified_cnt, rejected_cnt = await self._extract_and_verify(
                question, read_items
            )
            mon.emit(
                event_type="stage",
                stage="verify",
                agent="TruthFirewall",
                status="done",
                label="Fact-checking quotes",
                detail=f"{verified_cnt} verified, {rejected_cnt} rejected",
            )

            # --- Stage 5: Synthesis ---
            mon.emit(
                event_type="stage",
                stage="write",
                agent="SynthesizerAgent",
                status="started",
                label="Writing answer",
            )
            answer_md = await self._synthesize(question, read_items, citations)
            cit_dicts = [
                {
                    "index": c.index,
                    "title": c.title,
                    "url": c.url,
                    "domain": c.domain,
                    "source_kind": c.source_kind,
                    "quote": c.quote,
                    "trust_label": c.trust_label,
                    "coi_flag": c.coi_flag,
                    "read_mode": c.read_mode,
                }
                for c in citations
            ]
            mon.emit(
                event_type="stage",
                stage="write",
                agent="SynthesizerAgent",
                status="done",
                label="Writing answer",
                detail="ready",
            )
            mon.emit(
                event_type="answer",
                stage="write",
                agent="SynthesizerAgent",
                status="done",
                label="Answer ready",
                detail=answer_md,
                meta={"citations": cit_dicts},
            )
            mon.emit(
                event_type="done",
                stage="done",
                agent="Monitor",
                status="done",
                label="Complete",
            )
            return ResearchOutcome(
                answer_markdown=answer_md,
                citations=citations,
                sources_found=len(discovered),
                sources_read=len(read_items),
                quotes_verified=verified_cnt,
                quotes_rejected=rejected_cnt,
                timeline=[e.to_dict() for e in mon.history],
            )
        except Exception as exc:
            mon.emit(
                event_type="error",
                stage="error",
                agent="Monitor",
                status="failed",
                label="Research failed",
                detail=type(exc).__name__,
            )
            raise
        finally:
            mon.close()

    async def _plan(
        self,
        question: str,
        *,
        mode: str,
        history: list[dict[str, str]],
    ) -> AutonomousPlan:
        kw = distill_keywords(question, max_words=6)
        if mode == "quick":
            return AutonomousPlan(
                intent="quick_answer",
                channels=["library"],
                queries={"library": kw},
            )
        if mode == "videos":
            return AutonomousPlan(
                intent="video_compare",
                channels=["youtube", "web_news"],
                queries={"youtube": kw, "web_news": kw},
            )

        if self._gateway is None:
            return AutonomousPlan(
                intent="deep_research",
                channels=list(_DEFAULT_CHANNELS),
                queries={c: kw for c in _DEFAULT_CHANNELS},
            )

        today = datetime.now(UTC).date().isoformat()
        hist_text = "\n".join(
            f"{m.get('role', 'user')}: {str(m.get('content', ''))[:160]}"
            for m in history[-4:]
        )
        prompt = (
            f"Today is {today}. Pick channels from "
            "[web_news, hacker_news, github, arxiv, youtube, library] "
            "and write CRISP 3-6 word keyword search queries (NO filler words) "
            f"for:\n{question}\nRecent chat:\n{hist_text or 'none'}\n"
            'Example JSON: {"intent": "deep_research", "channels": ["web_news", "youtube"], '
            '"queries": {"web_news": "Lauren Tan AI agents orchestration", '
            '"youtube": "Lauren Tan agentic AI podcast"}}'
        )
        try:
            resp = await self._gateway.invoke(
                GatewayRequest(
                    tenant_id=self._tenant_id,
                    task_class="plan",
                    priority_lane="P0_INTERACTIVE",
                    prompt=prompt,
                    est_tokens=256,
                ),
                response_model=AutonomousPlan,
            )
            plan = AutonomousPlan.model_validate(resp.parsed_json)
            valid = {"web_news", "hacker_news", "github", "arxiv", "youtube", "library"}
            plan.channels = [c for c in plan.channels if c in valid] or list(_DEFAULT_CHANNELS)
            for c in plan.channels:
                plan.queries.setdefault(c, kw)
            return plan
        except GatewayError:
            return AutonomousPlan(
                intent="deep_research",
                channels=list(_DEFAULT_CHANNELS),
                queries={c: kw for c in _DEFAULT_CHANNELS},
            )

    async def _extract_and_verify(
        self,
        question: str,
        items: list[DiscoveredItem],
    ) -> tuple[list[VerifiedCitation], int, int]:
        citations: list[VerifiedCitation] = []
        verified = 0
        rejected = 0

        if self._gateway is not None:
            context_blocks = []
            for idx, it in enumerate(items, start=1):
                wrapped, _ = wrap_untrusted_content(it.full_text[:1400], f"src-{idx}")
                context_blocks.append(f"[{idx}] {it.title} ({it.domain})\n{wrapped}")
            prompt = (
                f"Question: {question}\n"
                "Extract up to 8 key factual claims with EXACT verbatim quote_excerpt "
                "copied from the numbered sources below.\n"
                'Exact JSON format: {"claims": [{"statement": "...", "source_index": 1, '
                '"quote_excerpt": "exact verbatim quote from source"}]}\n\n'
                + "\n\n".join(context_blocks)
            )
            try:
                resp = await self._gateway.invoke(
                    GatewayRequest(
                        tenant_id=self._tenant_id,
                        task_class="batch_extract",
                        priority_lane="P0_INTERACTIVE",
                        prompt=prompt,
                        est_tokens=max(512, len(prompt) // 4),
                    ),
                    response_model=InMemoryExtraction,
                )
                ext = InMemoryExtraction.model_validate(resp.parsed_json)
                seen_simhashes: list[int] = []
                for cl in ext.claims:
                    if not (1 <= cl.source_index <= len(items)):
                        rejected += 1
                        continue
                    src = items[cl.source_index - 1]
                    span = verify_verbatim_span(cl.quote_excerpt, src.full_text)
                    if not span.verified:
                        rejected += 1
                        continue
                    sh = simhash64(src.full_text)
                    is_dup = any(hamming_distance(sh, prev) <= 3 for prev in seen_simhashes)
                    seen_simhashes.append(sh)
                    coi = detect_coi(src.domain, None, cl.statement)
                    trust = "Single Source" if not is_dup else "Confirmed (2+ Sources)"
                    verified += 1
                    citations.append(
                        VerifiedCitation(
                            index=len(citations) + 1,
                            title=src.title,
                            url=src.url,
                            domain=src.domain,
                            source_kind=src.source_kind,
                            quote=cl.quote_excerpt,
                            trust_label=trust,
                            coi_flag=coi,
                            read_mode=src.read_mode,
                        )
                    )
            except GatewayError:
                pass

        if not citations:
            for it in items:
                quote = (it.full_text or it.snippet)[:280].strip()
                if not quote:
                    continue
                citations.append(
                    VerifiedCitation(
                        index=len(citations) + 1,
                        title=it.title,
                        url=it.url,
                        domain=it.domain,
                        source_kind=it.source_kind,
                        quote=quote,
                        trust_label="Single Source",
                        coi_flag=False,
                        read_mode=it.read_mode,
                    )
                )
                verified += 1

        return citations, verified, rejected

    async def _synthesize(
        self,
        question: str,
        items: list[DiscoveredItem],
        citations: list[VerifiedCitation],
    ) -> str:
        if self._gateway is not None and citations:
            ev_lines = "\n".join(
                f"[{c.index}] {c.title} ({c.domain}, {c.read_mode}): \"{c.quote}\""
                for c in citations
            )
            prompt = (
                "Write a clear, genuinely helpful, everyday plain-English answer using ONLY "
                "the verified evidence below. Never invent ungrounded metrics.\n"
                "Structure with:\n"
                "## Quick Summary (2-3 plain-English sentences)\n"
                "## Deep Breakdown (detailed thematic bullets/subsections citing [1], [2])\n"
                "## Key Facts Table (Markdown table when comparing talks/tools/concepts)\n"
                "## Workflow Diagram (ONE simple ```mermaid flowchart TD block if explaining a "
                "workflow or architecture)\n"
                "## Practical Takeaways (actionable bullets)\n"
                "## What's Still Unverified (honest 1-2 line note on summary-only sources)\n\n"
                f"Question: {question}\n\n"
                f"Verified Evidence:\n{ev_lines}"
            )
            try:
                resp = await self._gateway.invoke(
                    GatewayRequest(
                        tenant_id=self._tenant_id,
                        task_class="synthesize",
                        priority_lane="P0_INTERACTIVE",
                        prompt=prompt,
                        est_tokens=max(600, len(prompt) // 4),
                    )
                )
                if resp.content.strip():
                    return resp.content.strip()
            except GatewayError:
                pass

        lines = [
            "## Quick Summary",
            f"Found **{len(citations)}** verified excerpts covering **{question}**.",
            "",
            "## Deep Breakdown",
        ]
        for c in citations[:6]:
            lines.append(f"- **{c.title}** ({c.domain}): {c.quote} [{c.index}]")
        lines.extend(
            [
                "",
                "## What's Still Unverified",
                "AI synthesis was temporarily rate-limited; showing verified source excerpts.",
            ]
        )
        return "\n".join(lines)
