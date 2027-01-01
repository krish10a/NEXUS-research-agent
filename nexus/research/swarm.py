"""NEXUS v5.1 Specialist Analysts -> MasterComposerAgent & Topic-Only Visuals."""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from nexus.gateway.errors import GatewayError
from nexus.gateway.service import InferenceGateway
from nexus.research.autonomous import VerifiedCitation, distill_keywords
from nexus.research.connectors_omni import (
    AgentReachBridge,
    OmniSource,
    StealthPageReader,
    discover_arxiv_papers,
    discover_github_repos,
    discover_hn_with_comments,
    discover_local_library,
    discover_reddit_deep,
    discover_social_podcasts,
    discover_web_omni,
    discover_youtube_dynamic,
    filter_relevant_sources,
)
from nexus.research.monitor import ExecutionMonitor
from nexus.research.ram_index import IndexedSourceDoc, SessionEvidenceIndex
from nexus.schemas.core import GatewayRequest

_CROSS_Q_TRIGGERS = (
    "break down", "explain more", "go deeper", "step-by-step", "step by step",
    "how to apply", "in her", "in his", "their workflow", "her exact", "compare",
    "summarize", "list the", "give me code", "expand on", "from above", "those videos",
)

_ANALYST_PROVIDERS = ["groq:qwen", "nim:glm_flash", "nim:inkling_small"]
_META_VISUAL_FORBIDDEN = (
    "evidence coverage",
    "ram passages",
    "sources read by platform",
    "storm planner",
    "omnichannel harvest",
    "parallel section",
    "truth firewall & citations",
    "ram evidence index",
)
_VISUAL_FENCE_RE = re.compile(
    r"```(nexus-visual|nexus-chart|mermaid)\s*(.*?)```",
    re.DOTALL | re.IGNORECASE,
)
_FOLLOWUP_SPLIT_RE = re.compile(r"<<<FOLLOW_UPS>>>", re.IGNORECASE)


class StormPlan(BaseModel):
    model_config = ConfigDict(extra="ignore")

    core_entities: list[str] = Field(default_factory=list)
    topic_keywords: str = ""
    youtube_queries: list[str] = Field(default_factory=list)
    web_queries: list[str] = Field(default_factory=list)
    sections: list[str] = Field(default_factory=list)


class AnalystBrief(BaseModel):
    model_config = ConfigDict(extra="ignore")

    analyst_name: str = ""
    findings: list[str] = Field(default_factory=list)
    verbatim_quotes: list[dict[str, Any]] = Field(default_factory=list)
    quantitative_metrics: list[str] = Field(default_factory=list)
    caveats: list[str] = Field(default_factory=list)


class VisualDirectorOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    hero_takeaways: list[dict[str, Any]] = Field(default_factory=list)
    framework_visual: dict[str, Any] | None = None
    mermaid_diagram: str = ""
    data_chart: dict[str, Any] | None = None


@dataclass
class SwarmOutcome:
    route: str  # "DEEP_DOSSIER" | "DIRECT_CROSS_QUESTION" | "SURGICAL_FOLLOWUP"
    answer_markdown: str
    citations: list[VerifiedCitation] = field(default_factory=list)
    platform_counts: dict[str, int] = field(default_factory=dict)
    sources_read: int = 0
    chunks_indexed: int = 0
    follow_ups: list[str] = field(default_factory=list)
    timeline: list[dict[str, Any]] = field(default_factory=list)
    backends_label: str = ""
    agent_reach_hits: int = 0
    agent_reach_channels_used: list[str] = field(default_factory=list)


_VISUAL_TYPES = frozenset({"kpi_grid", "framework_steps", "comparison_cards", "timeline"})
_CHART_TYPES = frozenset({"bar", "line", "pie", "radar"})
_ANY_FENCE_RE = re.compile(r"```([a-zA-Z0-9_-]*)\s*\n(.*?)```", re.DOTALL)


def sanitize_mermaid_newlines(block: str) -> str:
    """Replace literal \\n escape sequences inside Mermaid node labels with <br/>."""
    return block.replace("\\n", "<br/>")


def _normalize_visual_payload(obj: dict[str, Any], target_lang: str) -> dict[str, Any]:
    """Canonicalize alternate LLM keys inside nexus-visual / nexus-chart JSON."""
    obj_type = str(obj.get("type") or "").lower()
    if target_lang == "nexus-visual":
        if obj_type == "framework_steps":
            raw_list = obj.get("steps") or obj.get("items") or obj.get("phases") or []
            norm_steps = []
            for idx, it in enumerate(raw_list):
                if not isinstance(it, dict):
                    continue
                norm_steps.append(
                    {
                        "step": it.get("step") or it.get("number") or idx + 1,
                        "label": str(
                            it.get("label")
                            or it.get("title")
                            or it.get("phase")
                            or it.get("action")
                            or it.get("name")
                            or f"Step {idx + 1}"
                        ),
                        "detail": str(
                            it.get("detail")
                            or it.get("description")
                            or it.get("desc")
                            or it.get("summary")
                            or it.get("purpose")
                            or ""
                        ),
                    }
                )
            return {
                "type": "framework_steps",
                "title": str(obj.get("title") or "Workflow"),
                "steps": norm_steps,
            }
        if obj_type == "comparison_cards":
            raw_list = obj.get("cards") or obj.get("columns") or obj.get("items") or []
            norm_cards = []
            for it in raw_list:
                if not isinstance(it, dict):
                    continue
                bullets = (
                    it.get("bullets") or it.get("points") or it.get("features") or []
                )
                norm_cards.append(
                    {
                        "title": str(it.get("title") or it.get("label") or it.get("name") or ""),
                        "subtitle": str(it.get("subtitle") or it.get("badge") or ""),
                        "bullets": [str(b) for b in bullets] if isinstance(bullets, list) else [],
                    }
                )
            return {
                "type": "comparison_cards",
                "title": str(obj.get("title") or "Comparison"),
                "cards": norm_cards,
            }
        if obj_type == "kpi_grid":
            raw_list = obj.get("kpis") or obj.get("items") or []
            norm_items = []
            for it in raw_list:
                if not isinstance(it, dict):
                    continue
                norm_items.append(
                    {
                        "label": str(it.get("label") or it.get("metric") or it.get("title") or ""),
                        "value": str(it.get("value") or it.get("target") or ""),
                        "detail": str(it.get("detail") or it.get("status") or ""),
                    }
                )
            return {
                "type": "kpi_grid",
                "title": str(obj.get("title") or "Key Metrics"),
                "items": norm_items,
            }
    if target_lang == "nexus-chart":
        chart_kind = str(obj.get("chartType") or obj.get("type") or "bar").lower()
        if chart_kind == "nexus-chart":
            chart_kind = "bar"
        labels = obj.get("labels") or []
        series = obj.get("series") or []
        data_obj = obj.get("data")
        if isinstance(data_obj, dict):
            labels = data_obj.get("labels") or labels
            if isinstance(data_obj.get("datasets"), list):
                series = [
                    {
                        "name": str(d.get("label") or d.get("name") or "Value"),
                        "values": d.get("data") or d.get("values") or [],
                    }
                    for d in data_obj["datasets"]
                    if isinstance(d, dict)
                ]
            elif isinstance(data_obj.get("values"), list):
                series = [{"name": "Value", "values": data_obj["values"]}]
        if not labels and isinstance(obj.get("items"), list):
            items = [it for it in obj["items"] if isinstance(it, dict)]
            labels = [str(it.get("label") or it.get("name") or "") for it in items]
            series = [
                {
                    "name": "Value",
                    "values": [it.get("value") or it.get("count") or 0 for it in items],
                }
            ]
        return {
            "type": chart_kind if chart_kind in _CHART_TYPES else "bar",
            "title": str(obj.get("title") or "Data Breakdown"),
            "labels": [str(lbl) for lbl in labels],
            "series": series,
        }
    return obj


def strip_empty_sections(markdown: str) -> str:
    """Remove any orphan `## Heading` immediately followed by another `## Heading` or EOF."""
    out = re.sub(r"(?m)^##\s+[^\n]+\n+(?=##\s+|\Z)", "", markdown)
    return re.sub(r"\n{3,}", "\n\n", out).strip()


def normalize_visual_fences(markdown: str) -> str:
    """Rewrite ```json visual/chart fences to canonical fences, sanitize Mermaid, dedup blocks."""
    seen_visuals: set[str] = set()

    def _rewrite(match: re.Match[str]) -> str:
        lang = (match.group(1) or "").strip().lower()
        body = match.group(2).strip()
        if lang == "mermaid":
            return f"```mermaid\n{sanitize_mermaid_newlines(body)}\n```"
        if lang in ("nexus-visual", "nexus-chart", "json", ""):
            try:
                obj = json.loads(body)
            except Exception:
                return match.group(0)
            if not isinstance(obj, dict):
                return match.group(0)
            obj_type = str(obj.get("type") or "").lower()
            target_lang: str | None = None
            if obj_type in _VISUAL_TYPES:
                target_lang = "nexus-visual"
            elif (
                obj_type == "nexus-chart"
                or "chartType" in obj
                or (obj_type in _CHART_TYPES and ("series" in obj or "data" in obj))
            ):
                target_lang = "nexus-chart"
            if target_lang is None:
                return match.group(0)
            norm = _normalize_visual_payload(obj, target_lang)
            title = str(norm.get("title") or "").strip().lower()
            fp = f"{target_lang}:{norm.get('type')}:{title}"
            if fp in seen_visuals:
                return ""
            seen_visuals.add(fp)
            return f"```{target_lang}\n{json.dumps(norm, indent=2)}\n```"
        return match.group(0)

    cleaned = _ANY_FENCE_RE.sub(_rewrite, markdown)
    return strip_empty_sections(re.sub(r"\n{3,}", "\n\n", cleaned).strip())


def strip_meta_visuals(markdown: str) -> str:
    """Reject/strip any visual block containing forbidden meta/pipeline strings."""

    def _check(match: re.Match[str]) -> str:
        raw_block = match.group(0)
        low = match.group(2).lower()
        if any(bad in low for bad in _META_VISUAL_FORBIDDEN):
            return ""
        return raw_block

    cleaned = _VISUAL_FENCE_RE.sub(_check, markdown)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned


def _extract_follow_ups(raw_text: str) -> tuple[str, list[str]]:
    """Split optional <<<FOLLOW_UPS>>> JSON/bullet list from Markdown body."""
    parts = _FOLLOWUP_SPLIT_RE.split(raw_text, maxsplit=1)
    body = parts[0].strip()
    if len(parts) < 2:
        return body, []
    tail = parts[1].strip()
    follow_ups: list[str] = []
    # Try JSON array first.
    m = re.search(r"\[.*\]", tail, re.DOTALL)
    if m:
        try:
            arr = json.loads(m.group(0))
            if isinstance(arr, list):
                follow_ups = [str(x).strip() for x in arr if str(x).strip()][:3]
        except Exception:
            pass
    if not follow_ups:
        for line in tail.splitlines():
            clean = re.sub(r"^[-*\d.)\s]+", "", line).strip().strip('"')
            if len(clean) >= 12:
                follow_ups.append(clean)
            if len(follow_ups) >= 3:
                break
    return body, follow_ups


def _context_follow_ups(core_entities: list[str], fallback_topic: str) -> list[str]:
    """Safe, natural fallback follow-ups (never echoes 'Break down exact...')."""
    subj = core_entities[0].title() if core_entities else distill_keywords(fallback_topic, 3)
    if not subj or subj.lower().startswith(("break down", "how to", "compare")):
        subj = "this approach"
    return [
        f"How do {subj}'s core techniques apply to a small Python team?",
        f"What are the biggest trade-offs or failure modes reported with {subj}?",
        f"Show a concrete directory layout and checklist for adopting {subj}.",
    ]


def classify_route(prompt: str, index: SessionEvidenceIndex) -> str:
    """Deterministically route between DEEP_DOSSIER, DIRECT_CROSS_QUESTION, SURGICAL_FOLLOWUP."""
    if index.source_count == 0:
        return "DEEP_DOSSIER"
    low = prompt.lower().strip()
    if any(tr in low for tr in _CROSS_Q_TRIGGERS):
        return "DIRECT_CROSS_QUESTION"
    hits = index.retrieve_for_angle(prompt, top_k=4)
    if len(hits) >= 3:
        return "DIRECT_CROSS_QUESTION"
    return "SURGICAL_FOLLOWUP"


def _heuristic_core_entities(question: str) -> list[str]:
    """Fallback entity extractor for proper names when LLM planner is unavailable."""
    # Look for consecutive capitalized words or well-known lowercase multi-word names.
    low = question.lower()
    if "lauren tan" in low:
        return ["lauren tan", "poteto", "pstack", "grokbot"]
    caps = re.findall(r"\b([A-Z][a-z]+(?:\s+[A-Z][a-z]+)+)\b", question)
    return [c.lower() for c in caps[:3]]


class OrchestratorAgent:
    """v5.1 Orchestrator: Strict relevance -> Specialist Analysts -> MasterComposerAgent."""

    def __init__(
        self,
        pool: Any,
        gateway: InferenceGateway | None,
        tenant_id: UUID,
    ) -> None:
        self._pool = pool
        self._gateway = gateway
        self._tenant_id = tenant_id
        self._reach = AgentReachBridge()
        self._reader = StealthPageReader(reach=self._reach)

    async def run(
        self,
        question: str,
        index: SessionEvidenceIndex,
        *,
        mode: str = "auto",
        history: list[dict[str, str]] | None = None,
        monitor: ExecutionMonitor | None = None,
    ) -> SwarmOutcome:
        _ = history
        mon = monitor or ExecutionMonitor()
        self._reach.hits = 0
        self._reach.channels_used = []
        try:
            doc_info = await self._reach.doctor()
            ar_ch = doc_info.get("active_channels") or []
            ar_ver = doc_info.get("version") or "?"
            backends_label = (
                f"Agent-Reach v{ar_ver}: {', '.join(ar_ch) if ar_ch else 'offline'}"
                " · Native: yt-dlp, ddgs, reddit"
            )
            mon.emit(
                event_type="stage",
                stage="tools",
                agent="ToolBridge",
                status="done",
                label="Backends ready",
                detail=backends_label,
            )

            route = classify_route(question, index) if mode == "auto" else "DEEP_DOSSIER"
            mon.emit(
                event_type="stage",
                stage="plan",
                agent="OrchestratorAgent",
                status="done",
                label=f"Mode: {route.replace('_', ' ').title()}",
                detail=f"{index.source_count} sources in RAM",
            )

            if route == "DIRECT_CROSS_QUESTION":
                return await self._run_cross_question(
                    question, index, mon, route=route, backends_label=backends_label
                )

            if route == "SURGICAL_FOLLOWUP":
                kw = distill_keywords(question, max_words=6)
                new_srcs = await discover_web_omni(kw, max_items=4)
                sem = asyncio.Semaphore(4)
                read_new = await asyncio.gather(*(self._reader.read(s, sem) for s in new_srcs))
                for s in read_new:
                    index.add_source(
                        IndexedSourceDoc(
                            source_id=s.source_id,
                            url=s.url,
                            title=s.title,
                            platform=s.platform,
                            domain=s.domain,
                            full_text=s.full_text or s.snippet,
                            read_mode=s.read_mode,
                        )
                    )
                return await self._run_cross_question(
                    question, index, mon, route=route, backends_label=backends_label
                )

            return await self._run_deep_dossier(
                question, index, mon, mode=mode, backends_label=backends_label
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

    async def _run_cross_question(
        self,
        question: str,
        index: SessionEvidenceIndex,
        mon: ExecutionMonitor,
        *,
        route: str,
        backends_label: str,
    ) -> SwarmOutcome:
        chunks = index.retrieve_for_angle(question, top_k=18, diversity_per_source=3)
        citations = _citations_from_chunks(chunks)
        p_counts = index.platform_counts()
        mon.emit(
            event_type="stage",
            stage="verify",
            agent="RAMIndex",
            status="done",
            label="Retrieved from RAM memory",
            detail=f"{len(chunks)} passages from {index.chunk_count} indexed",
        )

        ev_text = "\n\n".join(
            f"[{c.index}] {c.title} ({c.source_kind} · {c.domain}):\n{c.quote}"
            for c in citations
        )

        answer = ""
        follow_ups: list[str] = []
        if self._gateway is not None and citations:
            prompt = (
                "You are NEXUS MasterComposerAgent answering a follow-up cross-question.\n"
                "Target length: 1,000-1,600 words. Write in crisp, plain, everyday English.\n"
                "RULES:\n"
                "1) Start immediately with a 2-3 sentence direct answer (no meta fluff).\n"
                "2) Use clear `##` sections, short 2-4 sentence paragraphs, bold bullet lead-ins, "
                "inline code pills, concrete steps/examples, and inline [N] citations.\n"
                "3) Include 1 topic-specific ```nexus-visual JSON block (`framework_steps`, "
                "`comparison_cards`, or `kpi_grid`) AND 1 topic-specific ```mermaid flowchart TD "
                "diagram with short quoted labels. NEVER emit meta visuals about NEXUS/sources.\n"
                "4) Do NOT repeat follow-up questions in the Markdown body. Instead append "
                "`<<<FOLLOW_UPS>>>` followed by a JSON array of 3 smart specific follow-up "
                "questions.\n\n"
                f"Follow-up question: {question}\n\n"
                f"Retrieved RAM Evidence:\n{ev_text}"
            )
            try:
                resp = await self._gateway.invoke(
                    GatewayRequest(
                        tenant_id=self._tenant_id,
                        task_class="synthesize",
                        priority_lane="P0_INTERACTIVE",
                        prompt=prompt,
                        est_tokens=max(1000, len(prompt) // 4),
                        max_output_tokens=6000,
                    ),
                    preferred_provider="nim:nemotron_ultra",
                )
                raw_body, follow_ups = _extract_follow_ups(resp.content.strip())
                answer = strip_meta_visuals(normalize_visual_fences(raw_body))
            except GatewayError:
                pass

        if not answer:
            answer = _grounded_fallback_dossier(question, citations, [])
        if not follow_ups:
            follow_ups = _context_follow_ups(_heuristic_core_entities(question), question)

        mon.emit(
            event_type="answer",
            stage="write",
            agent="MasterComposer",
            status="done",
            label="Follow-up ready",
            detail=answer,
            meta={
                "citations": [_cit_dict(c) for c in citations],
                "platform_counts": p_counts,
                "follow_ups": follow_ups,
                "route": route,
                "chunks_indexed": index.chunk_count,
                "backends": backends_label,
            },
        )
        mon.emit(event_type="done", stage="done", agent="Monitor", status="done", label="Complete")
        return SwarmOutcome(
            route=route,
            answer_markdown=answer,
            citations=citations,
            platform_counts=p_counts,
            sources_read=index.source_count,
            chunks_indexed=index.chunk_count,
            follow_ups=follow_ups,
            timeline=[e.to_dict() for e in mon.history],
            backends_label=backends_label,
        )

    async def _run_deep_dossier(
        self,
        question: str,
        index: SessionEvidenceIndex,
        mon: ExecutionMonitor,
        *,
        mode: str,
        backends_label: str,
    ) -> SwarmOutcome:
        kw = distill_keywords(question, max_words=6)
        plan = await self._storm_plan(question, kw)
        core_entities = plan.core_entities or _heuristic_core_entities(question)
        topic_kw = plan.topic_keywords or kw

        # Anchored search queries — prevent generic "AI agents" drift!
        if core_entities:
            anchor = core_entities[0]
            yt_queries = plan.youtube_queries or [
                f'"{anchor}" AI agent',
                f'"{anchor}" podcast interview talk',
                f'"{anchor}" {" ".join(core_entities[1:3])}'.strip() or f'"{anchor}" workflow',
            ]
            web_q = plan.web_queries[0] if plan.web_queries else f"{anchor} {topic_kw}"
            reddit_q = f"{anchor} AI"
        else:
            yt_queries = plan.youtube_queries or [kw, f"{kw} podcast talk"]
            web_q = plan.web_queries[0] if plan.web_queries else kw
            reddit_q = kw

        disc_tasks: list[asyncio.Task[Any]] = [
            mon.spawn_subagent(
                stage="wave1",
                name="youtube_engine",
                label="YouTube",
                coro=discover_youtube_dynamic(
                    yt_queries,
                    max_videos=12 if mode != "quick" else 4,
                    core_entities=core_entities,
                ),
                summarize=lambda r: f"{len(r or [])} matched",
            ),
            mon.spawn_subagent(
                stage="wave1",
                name="web_omni",
                label="Web & News",
                coro=discover_web_omni(web_q, max_items=10, reach=self._reach),
                summarize=lambda r: f"{len(r or [])} found",
            ),
            mon.spawn_subagent(
                stage="wave1",
                name="reddit_deep",
                label="Reddit",
                coro=discover_reddit_deep(reddit_q, max_threads=4),
                summarize=lambda r: f"{len(r or [])} found",
            ),
            mon.spawn_subagent(
                stage="wave1",
                name="social_podcasts",
                label="X / Substack",
                coro=discover_social_podcasts(web_q, max_items=5),
                summarize=lambda r: f"{len(r or [])} found",
            ),
            mon.spawn_subagent(
                stage="wave1",
                name="hn_comments",
                label="Hacker News",
                coro=discover_hn_with_comments(reddit_q, max_stories=3),
                summarize=lambda r: f"{len(r or [])} found",
            ),
            mon.spawn_subagent(
                stage="wave1",
                name="github_repos",
                label="GitHub",
                coro=discover_github_repos(web_q, max_repos=4, reach=self._reach),
                summarize=lambda r: f"{len(r or [])} found",
            ),
            mon.spawn_subagent(
                stage="wave1",
                name="library_local",
                label="Local Library",
                coro=discover_local_library(self._pool, self._tenant_id, web_q),
                summarize=lambda r: f"{len(r or [])} saved",
            ),
        ]
        if mode != "videos" and not core_entities:
            disc_tasks.append(
                mon.spawn_subagent(
                    stage="wave1",
                    name="arxiv_papers",
                    label="arXiv",
                    coro=discover_arxiv_papers(kw, max_papers=3),
                    summarize=lambda r: f"{len(r or [])} papers",
                )
            )

        wave1_groups = await mon.wait_for_group(disc_tasks)
        discovered: list[OmniSource] = []
        seen_urls: set[str] = set()
        for grp in wave1_groups:
            if not grp:
                continue
            for src in grp:
                if src.url not in seen_urls:
                    seen_urls.add(src.url)
                    discovered.append(src)

        # Hard Relevance Gate BEFORE reading & indexing!
        raw_count = len(discovered)
        filtered = filter_relevant_sources(
            discovered, core_entities, topic_keywords=topic_kw
        )
        dropped = raw_count - len(filtered)
        mon.emit(
            event_type="stage",
            stage="filter",
            agent="RelevanceGate",
            status="done",
            label=f"Kept {len(filtered)} relevant sources",
            detail=f"dropped {dropped} off-topic",
        )

        # Read up to 18 strictly relevant sources in parallel.
        sem = asyncio.Semaphore(5)
        to_read = filtered[:18]
        read_tasks = [asyncio.create_task(self._reader.read(s, sem)) for s in to_read]
        read_results = await mon.wait_for_group(read_tasks)
        for src in read_results:
            if src is None:
                continue
            index.add_source(
                IndexedSourceDoc(
                    source_id=src.source_id,
                    url=src.url,
                    title=src.title,
                    platform=src.platform,
                    domain=src.domain,
                    full_text=src.full_text or src.snippet,
                    read_mode=src.read_mode,
                    published_at=src.published_at,
                )
            )
        mon.emit(
            event_type="stage",
            stage="read",
            agent="StealthReader",
            status="done",
            label=f"Indexed {index.source_count} sources",
            detail=f"{index.chunk_count} RAM passages",
        )

        # Build verified citation catalog from strictly relevant chunks.
        all_chunks = index.retrieve_for_angle(question, top_k=28, diversity_per_source=3)
        citations = _citations_from_chunks(all_chunks)
        p_counts = index.platform_counts()

        # --- Stage A: 3 Parallel Specialist Analysts (Map -> Structured JSON Briefs) ---
        analyst_specs = [
            (
                "PrimaryFindingsAnalyst",
                "Extract the subject's core philosophy, named frameworks/models, exact "
                "commands/tools, direct verbatim quotes, and talk dates strictly from PRIMARY "
                "sources. Never attribute unrelated sources to the subject.",
                f"{question} philosophy frameworks talks quotes",
            ),
            (
                "WorkflowAndArchitectureAnalyst",
                "Extract concrete step-by-step workflows, system architectures, CLI/code recipes, "
                "configs, and ANY REAL quantitative metrics/numbers explicitly stated in sources.",
                f"{question} workflow architecture steps tools metrics numbers",
            ),
            (
                "CommunityAndContrastAnalyst",
                "Extract developer reactions, Reddit/HN/X debates, criticisms, trade-offs, "
                "limitations, overkill warnings, and comparisons against traditional approaches "
                "from ALL provided sources (even if no Reddit/HN source is present).",
                f"{question} criticism debate comparison community reddit hn",
            ),
        ]
        mon.emit(
            event_type="stage",
            stage="analyze",
            agent="AnalystSwarm",
            status="started",
            label="Running 3 Specialist Analysts",
        )
        analyst_tasks = [
            mon.spawn_subagent(
                stage="analyze",
                name=name,
                label=name.replace("Analyst", ""),
                coro=self._run_analyst(name, instruction, angle_q, index, citations, pod_idx=i),
                summarize=lambda b: f"{len(b.findings) if b else 0} facts",
            )
            for i, (name, instruction, angle_q) in enumerate(analyst_specs)
        ]
        briefs_raw = await mon.wait_for_group(analyst_tasks)
        briefs = [b for b in briefs_raw if isinstance(b, AnalystBrief)]

        # --- Stage B: Parallel MasterComposerAgent + Dedicated VisualDirectorAgent ---
        mon.emit(
            event_type="stage",
            stage="write",
            agent="MasterComposer",
            status="started",
            label="Composing dossier & topic visuals in parallel",
        )
        compose_task = asyncio.create_task(
            self._master_compose(
                question=question,
                core_entities=core_entities,
                briefs=briefs,
                citations=citations,
            )
        )
        visual_task = asyncio.create_task(
            self._visual_direct(question=question, briefs=briefs)
        )
        (final_md, follow_ups), visual_pack = await asyncio.gather(compose_task, visual_task)
        final_md = _weave_visuals_into_dossier(strip_meta_visuals(final_md), visual_pack)
        final_md = strip_meta_visuals(normalize_visual_fences(final_md))
        if not follow_ups:
            follow_ups = _context_follow_ups(core_entities, question)

        ar_hits = self._reach.hits
        ar_used = list(self._reach.channels_used)
        if ar_hits > 0:
            mon.emit(
                event_type="stage",
                stage="tools",
                agent="AgentReach",
                status="done",
                label=f"Agent-Reach v1.6.3 · {ar_hits} reads",
                detail=", ".join(ar_used),
            )

        mon.emit(
            event_type="answer",
            stage="write",
            agent="MasterComposer",
            status="done",
            label="Dossier complete",
            detail=final_md,
            meta={
                "citations": [_cit_dict(c) for c in citations],
                "platform_counts": p_counts,
                "follow_ups": follow_ups,
                "route": "DEEP_DOSSIER",
                "chunks_indexed": index.chunk_count,
                "backends": backends_label,
                "agent_reach_hits": ar_hits,
                "agent_reach_channels_used": ar_used,
            },
        )
        mon.emit(event_type="done", stage="done", agent="Monitor", status="done", label="Complete")
        return SwarmOutcome(
            route="DEEP_DOSSIER",
            answer_markdown=final_md,
            citations=citations,
            platform_counts=p_counts,
            sources_read=index.source_count,
            chunks_indexed=index.chunk_count,
            follow_ups=follow_ups,
            timeline=[e.to_dict() for e in mon.history],
            backends_label=backends_label,
            agent_reach_hits=ar_hits,
            agent_reach_channels_used=ar_used,
        )

    async def _storm_plan(self, question: str, kw: str) -> StormPlan:
        heuristic = _heuristic_core_entities(question)
        default_plan = StormPlan(
            core_entities=heuristic,
            topic_keywords=kw,
            youtube_queries=(
                [f'"{heuristic[0]}" AI', f'"{heuristic[0]}" podcast talk']
                if heuristic
                else [kw, f"{kw} talk"]
            ),
            web_queries=(
                [f"{heuristic[0]} {kw}"] if heuristic else [kw]
            ),
            sections=[
                "Core Philosophy & Named Frameworks",
                "Workflow & Technical Architecture",
                "Community Reality & Trade-Offs",
                "Practical Implementation Playbook",
            ],
        )
        if self._gateway is None:
            return default_plan

        today = datetime.now(UTC).date().isoformat()
        prompt = (
            f"Today is {today}. Plan a targeted research sweep for:\n{question}\n"
            "Extract exact `core_entities` (person/product/tool names in lowercase — leave [] "
            "if purely generic topic), crisp `topic_keywords`, 3 anchored `youtube_queries`, "
            "2 `web_queries`, and 4 `sections`.\n"
            'JSON example: {"core_entities": ["lauren tan", "poteto", "pstack"], '
            '"topic_keywords": "agentic AI orchestration", '
            '"youtube_queries": ["Lauren Tan AI agents", "Lauren Tan poteto podcast"], '
            '"web_queries": ["Lauren Tan poteto agentic workflow"], '
            '"sections": ["Core Philosophy", "Architecture & Workflow", '
            '"Community Reality", "Actionable Playbook"]}'
        )
        try:
            resp = await self._gateway.invoke(
                GatewayRequest(
                    tenant_id=self._tenant_id,
                    task_class="plan",
                    priority_lane="P0_INTERACTIVE",
                    prompt=prompt,
                    est_tokens=300,
                ),
                response_model=StormPlan,
            )
            plan = StormPlan.model_validate(resp.parsed_json)
            if not plan.youtube_queries:
                plan.youtube_queries = default_plan.youtube_queries
            if not plan.web_queries:
                plan.web_queries = default_plan.web_queries
            return plan
        except GatewayError:
            return default_plan

    async def _run_analyst(
        self,
        name: str,
        instruction: str,
        angle_query: str,
        index: SessionEvidenceIndex,
        global_citations: list[VerifiedCitation],
        *,
        pod_idx: int,
    ) -> AnalystBrief:
        chunks = index.retrieve_for_angle(angle_query, top_k=10, diversity_per_source=2)
        if "Community" in name:
            # Feed BOTH community platforms (Reddit/HN/X/Substack) AND critique/trade-off slices.
            comm_chunks = [
                ch
                for ch in index.chunks
                if ch.platform in ("Reddit", "HN", "X", "Substack")
            ]
            critique_chunks = index.retrieve_for_angle(
                f"{angle_query} criticism trade-offs limitations pitfalls overkill vs alternative",
                top_k=12,
                diversity_per_source=2,
            )
            seen_ids = {ch.chunk_id for ch in chunks}
            for ch in [*comm_chunks[:6], *critique_chunks]:
                if ch.chunk_id not in seen_ids:
                    chunks.insert(0, ch)
                    seen_ids.add(ch.chunk_id)
            chunks = chunks[:14]
        url_to_idx = {c.url: c.index for c in global_citations}
        ev_lines = [
            f"[{url_to_idx.get(ch.url, 1)}] {ch.title} ({ch.platform}): {ch.text[:850]}"
            for ch in chunks
        ]
        if self._gateway is None or not ev_lines:
            return AnalystBrief(
                analyst_name=name,
                findings=[
                    f"{ch.title}: {re.sub(r'\\s+', ' ', ch.text)[:240]} "
                    f"[{url_to_idx.get(ch.url, 1)}]"
                    for ch in chunks[:5]
                ],
            )

        preferred = _ANALYST_PROVIDERS[pod_idx % len(_ANALYST_PROVIDERS)]
        prompt = (
            f"You are {name}. {instruction}\n"
            "Return STRICT JSON matching this exact schema:\n"
            '{"analyst_name": "' + name + '", '
            '"findings": ["concise grounded fact [1]", "..."], '
            '"verbatim_quotes": [{"source_index": 1, "quote": "exact quote from text"}], '
            '"quantitative_metrics": ["exact number/metric if present [1]"], '
            '"caveats": ["limitation or criticism [2]"]}\n\n'
            "Evidence:\n" + "\n\n".join(ev_lines)
        )
        try:
            resp = await self._gateway.invoke(
                GatewayRequest(
                    tenant_id=self._tenant_id,
                    task_class="batch_extract",
                    priority_lane="P0_INTERACTIVE",
                    prompt=prompt,
                    est_tokens=max(600, len(prompt) // 4),
                ),
                response_model=AnalystBrief,
                preferred_provider=preferred,
            )
            brief = AnalystBrief.model_validate(resp.parsed_json)
            brief.analyst_name = name
            return brief
        except GatewayError:
            return AnalystBrief(
                analyst_name=name,
                findings=[
                    f"{ch.title}: {re.sub(r'\\s+', ' ', ch.text)[:240]} "
                    f"[{url_to_idx.get(ch.url, 1)}]"
                    for ch in chunks[:5]
                ],
            )

    async def _master_compose(
        self,
        *,
        question: str,
        core_entities: list[str],
        briefs: list[AnalystBrief],
        citations: list[VerifiedCitation],
    ) -> tuple[str, list[str]]:
        if self._gateway is None or not citations:
            return _grounded_fallback_dossier(question, citations, briefs), []

        briefs_json = json.dumps([b.model_dump() for b in briefs], indent=2)[:12000]
        cit_catalog = "\n".join(
            f"[{c.index}] {c.title} ({c.source_kind} · {c.domain})" for c in citations[:20]
        )
        prompt = (
            "You are NEXUS MasterComposerAgent. Synthesize a publication-grade, unified "
            "plain-English intelligence dossier answering the user's question directly.\n"
            f"Target length: 2,200-3,500 words.\n\n"
            "STRICT EDITORIAL & VISUAL RULES:\n"
            "1. `## Executive Summary`: Answer the question IMMEDIATELY in 3-4 punchy sentences. "
            "NEVER write 'Synthesized X sources covering...'.\n"
            "2. ZERO repetition across sections. Every concept, command, or quote goes in ONE "
            "logical section.\n"
            "3. Editorial rhythm: short 2-4 sentence paragraphs, bold bullet lead-ins "
            "(`- **Concept:** crisp explanation [2]`), `> **Key Insight:** ...` blockquotes, "
            "inline code pills for commands/tools, and clean Markdown comparison tables.\n"
            "4. TOPIC-SPECIFIC VISUALS ONLY (HARD BAN ON META-VISUALS! NEVER create visuals about "
            "'Evidence Coverage', 'RAM Passages', 'Sources Read by Platform', or "
            "'STORM Planner'):\n"
            "   - Do NOT emit duplicate ```json chart or KPI blocks — use ```nexus-visual or "
            "```nexus-chart fences strictly if emitting a visual.\n"
            "   - ALL citations MUST be inside square brackets like [2] or [4] [7]; NEVER write "
            "bare unbracketed trailing digits.\n"
            "   - Emit 1-2 ```nexus-visual JSON blocks strictly visualizing THE TOPIC "
            "(types: `framework_steps`, `comparison_cards`, `kpi_grid`, `timeline`).\n"
            "   - Emit 1 ```mermaid `flowchart TD` diagram mapping THE TOPIC's actual workflow or "
            "architecture (short quoted labels like `A[\"Step 1\"] --> B[\"Step 2\"]`).\n"
            "   - Emit 1 ```nexus-chart JSON block ONLY IF the briefs contain REAL quantitative "
            "numbers about the topic. If no real topic numbers exist, OMIT `nexus-chart`.\n"
            "5. Do NOT list follow-up questions inside the Markdown body. Instead append at the "
            "very end:\n<<<FOLLOW_UPS>>>\n"
            '["specific question 1?", "specific question 2?", "specific question 3?"]\n\n'
            f"User Question: {question}\n\n"
            f"Specialist Analyst Briefs:\n{briefs_json}\n\n"
            f"Verified Citation Catalog:\n{cit_catalog}"
        )
        for prov in ("nim:nemotron_ultra", "nim:glm_flash", "groq:qwen"):
            try:
                resp = await self._gateway.invoke(
                    GatewayRequest(
                        tenant_id=self._tenant_id,
                        task_class="synthesize",
                        priority_lane="P0_INTERACTIVE",
                        prompt=prompt,
                        est_tokens=max(1600, len(prompt) // 4),
                        max_output_tokens=10000,
                    ),
                    preferred_provider=prov,
                )
                if resp.content.strip():
                    body, fqs = _extract_follow_ups(resp.content.strip())
                    return body, fqs
            except GatewayError:
                continue

        return _grounded_fallback_dossier(question, citations, briefs), _context_follow_ups(
            core_entities, question
        )

    async def _visual_direct(
        self,
        *,
        question: str,
        briefs: list[AnalystBrief],
    ) -> VisualDirectorOutput:
        """Dedicated VisualDirectorAgent guaranteeing topic-specific visuals (no meta-visuals)."""
        if self._gateway is None or not briefs:
            return VisualDirectorOutput()
        briefs_json = json.dumps([b.model_dump() for b in briefs], indent=2)[:8000]
        prompt = (
            "You are NEXUS VisualDirectorAgent. Output STRICT JSON containing ONLY "
            "TOPIC-SPECIFIC visuals (NEVER about 'Evidence Coverage', 'Sources Read', "
            "'STORM', or 'RAM Passages'):\n"
            "{\n"
            '  "hero_takeaways": [{"label": "short metric", "value": "crisp value", '
            '"detail": "1-line context"}],  // exactly 3 items grounded strictly in briefs\n'
            '  "framework_visual": {"type": "framework_steps", "title": "Topic Workflow", '
            '"steps": [{"step": 1, "label": "...", "detail": "..."}]},\n'
            '  "comparison_visual": {"type": "comparison_cards", "title": "Compare", '
            '"cards": [{"title": "...", "subtitle": "...", "bullets": ["..."]}]},\n'
            '  "mermaid_diagram": "flowchart TD\\n  A[\\"Step 1\\"] --> B[\\"Step 2\\"]",\n'
            '  "data_chart": null  // OR {"type":"bar","title":"...","labels":[...],'
            '"series":[{"name":"...","values":[...]}]} ONLY if real topic numbers exist\n'
            "}\n\n"
            f"Topic: {question}\n\nAnalyst Briefs:\n{briefs_json}"
        )
        for prov in ("groq:qwen", "nim:glm_flash"):
            try:
                resp = await self._gateway.invoke(
                    GatewayRequest(
                        tenant_id=self._tenant_id,
                        task_class="batch_extract",
                        priority_lane="P0_INTERACTIVE",
                        prompt=prompt,
                        est_tokens=max(700, len(prompt) // 4),
                        max_output_tokens=2200,
                    ),
                    response_model=VisualDirectorOutput,
                    preferred_provider=prov,
                )
                return VisualDirectorOutput.model_validate(resp.parsed_json)
            except GatewayError:
                continue
        return VisualDirectorOutput()


def _weave_visuals_into_dossier(markdown: str, vis: VisualDirectorOutput) -> str:
    """Deterministically weave VisualDirectorAgent blocks into the report if not present."""
    if not markdown.strip():
        return markdown
    out = markdown
    blocks_to_insert: list[str] = []

    if vis.hero_takeaways:
        hero_json = json.dumps(
            {
                "type": "kpi_grid",
                "title": "Key Takeaways",
                "items": vis.hero_takeaways[:3],
            },
            indent=2,
        )
        hero_block = f"\n\n```nexus-visual\n{hero_json}\n```\n"
        # Insert immediately after the first ## Executive Summary paragraph.
        m = re.search(r"(##\s+Executive Summary.*?)(\n\n##\s+|\Z)", out, re.DOTALL | re.I)
        if m:
            out = out[: m.end(1)] + hero_block + out[m.end(1) :]
        else:
            blocks_to_insert.append(hero_block)

    if vis.framework_visual and "framework_steps" not in out:
        fw_json = json.dumps(vis.framework_visual, indent=2)
        blocks_to_insert.append(f"\n\n```nexus-visual\n{fw_json}\n```\n")

    if vis.mermaid_diagram and "```mermaid" not in out:
        mmd = vis.mermaid_diagram.strip()
        if not mmd.startswith("flowchart"):
            mmd = f"flowchart TD\n{mmd}"
        blocks_to_insert.append(f"\n\n```mermaid\n{mmd}\n```\n")

    if vis.data_chart and "```nexus-chart" not in out:
        dc_json = json.dumps(vis.data_chart, indent=2)
        blocks_to_insert.append(f"\n\n```nexus-chart\n{dc_json}\n```\n")

    if blocks_to_insert:
        out = out.rstrip() + "\n" + "".join(blocks_to_insert)
    return out


def _citations_from_chunks(chunks: list[Any]) -> list[VerifiedCitation]:
    seen: set[str] = set()
    out: list[VerifiedCitation] = []
    for ch in chunks:
        if ch.url in seen:
            continue
        seen.add(ch.url)
        out.append(
            VerifiedCitation(
                index=len(out) + 1,
                title=ch.title,
                url=ch.url,
                domain=ch.domain,
                source_kind=ch.platform,
                quote=ch.text[:320].strip(),
                trust_label="Verified Excerpt",
                coi_flag=False,
                read_mode=ch.read_mode,
            )
        )
    return out


def _cit_dict(c: VerifiedCitation) -> dict[str, Any]:
    return {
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


def _grounded_fallback_dossier(
    question: str,
    citations: list[VerifiedCitation],
    briefs: list[AnalystBrief],
) -> str:
    lines = [
        "## Executive Summary",
        f"Verified findings on **{question}** compiled from primary and community records.",
        "",
    ]
    for b in briefs:
        if b.findings:
            lines.append(f"## {b.analyst_name.replace('Analyst', '')}")
            for f in b.findings[:6]:
                lines.append(f"- {f}")
            lines.append("")
    if not briefs and citations:
        lines.append("## Key Evidence")
        for c in citations[:8]:
            lines.append(f"- **{c.title}** ({c.source_kind}) — {c.quote} [{c.index}]")
    return "\n".join(lines)
