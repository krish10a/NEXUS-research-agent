"""Integration tests for NEXUS v5.0 Supercomputer (RAM index, swarm, stealth, Telegram)."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch
from uuid import UUID

from nexus.api.telegram import _chunk_text, markdown_to_telegram_html
from nexus.research import connectors_omni, swarm
from nexus.research.connectors_omni import OmniSource, StealthPageReader
from nexus.research.ram_index import IndexedSourceDoc, SessionEvidenceIndex
from nexus.research.swarm import OrchestratorAgent, classify_route

TENANT_ID = UUID("00000000-0000-0000-0000-000000000001")


def test_ram_index_zero_truncation_per_angle() -> None:
    idx = SessionEvidenceIndex(chunk_words=100, overlap_words=20)
    filler = " ".join(["general architecture discussion about systems"] * 60)
    text = (
        f"Intro notes about prompt engineering. {filler} "
        "MIDDLE_NEEDLE: Deterministic SQL control plane replaces brittle loops via fencing tokens. "
        f"{filler} "
        "END_NEEDLE: Cross-family adversarial auditing catches hallucinated quotes reliably."
    )
    added = idx.add_source(
        IndexedSourceDoc(
            source_id="src-long-1",
            url="https://example.com/long-talk",
            title="Long Agent Talk",
            platform="youtube",
            domain="example.com",
            full_text=text,
            read_mode="transcript",
        )
    )
    assert added >= 6
    assert len(idx.chunks) >= 6
    assert idx.platform_counts() == {"youtube": 1}

    mid_hits = idx.retrieve_for_angle("fencing tokens deterministic SQL control plane", top_k=3)
    assert mid_hits
    assert any("MIDDLE_NEEDLE" in h.text for h in mid_hits)

    end_hits = idx.retrieve_for_angle("cross-family adversarial auditing quotes", top_k=3)
    assert end_hits
    assert any("END_NEEDLE" in h.text for h in end_hits)


def test_classify_route_transitions() -> None:
    idx = SessionEvidenceIndex()
    assert classify_route("Tell me about Lauren Tan agentic AI", idx) == "DEEP_DOSSIER"

    idx.add_source(
        IndexedSourceDoc(
            source_id="s1",
            url="https://example.com/lauren",
            title="Lauren Tan Agentic Workflow",
            platform="youtube",
            domain="example.com",
            full_text=(
                "Lauren Tan describes agentic AI orchestration using planner, worker, "
                "and verifier loops with strict Python validation gates."
            ),
            read_mode="transcript",
        )
    )
    assert (
        classify_route("Break down her exact workflow step-by-step for Python", idx)
        == "DIRECT_CROSS_QUESTION"
    )
    assert classify_route("quantum computing cryogenic dilution refrigerators", idx) == (
        "SURGICAL_FOLLOWUP"
    )


async def test_orchestrator_cross_question_zero_external_fetch() -> None:
    idx = SessionEvidenceIndex()
    idx.add_source(
        IndexedSourceDoc(
            source_id="s1",
            url="https://example.com/talk",
            title="Agentic Orchestration Talk",
            platform="youtube",
            domain="example.com",
            full_text=(
                "Agentic orchestration uses typed task graphs, parallel readers, "
                "and verbatim quote verification before synthesis."
            ),
            read_mode="transcript",
        )
    )
    agent = OrchestratorAgent(pool=None, gateway=None, tenant_id=TENANT_ID)
    with patch.object(
        swarm, "discover_web_omni", new_callable=AsyncMock
    ) as mock_web, patch.object(
        swarm, "discover_youtube_dynamic", new_callable=AsyncMock
    ) as mock_yt:
        outcome = await agent.run(
            "Break down her exact workflow step-by-step",
            idx,
            mode="auto",
        )
    assert outcome.route == "DIRECT_CROSS_QUESTION"
    assert mock_web.await_count == 0
    assert mock_yt.await_count == 0
    assert outcome.answer_markdown


async def test_orchestrator_surgical_followup_triggers_web_only() -> None:
    idx = SessionEvidenceIndex()
    idx.add_source(
        IndexedSourceDoc(
            source_id="s1",
            url="https://example.com/talk",
            title="Agentic Orchestration Talk",
            platform="youtube",
            domain="example.com",
            full_text="Structured JSON schemas keep LLM extraction safe.",
            read_mode="transcript",
        )
    )
    fake_src = OmniSource(
        source_id="s2",
        url="https://example.com/quantum",
        title="Quantum Refrigerators Overview",
        platform="Web",
        domain="example.com",
        snippet="Dilution refrigerators cool qubits to millikelvin temperatures.",
        full_text="Dilution refrigerators cool superconducting qubits to 10 millikelvin.",
        read_mode="full_page",
    )
    agent = OrchestratorAgent(pool=None, gateway=None, tenant_id=TENANT_ID)
    with patch.object(
        swarm, "discover_web_omni", new=AsyncMock(return_value=[fake_src])
    ) as mock_web, patch.object(
        StealthPageReader, "read", new=AsyncMock(return_value=fake_src)
    ):
        outcome = await agent.run(
            "quantum computing cryogenic dilution refrigerators",
            idx,
            mode="auto",
        )
    assert outcome.route == "SURGICAL_FOLLOWUP"
    assert mock_web.await_count == 1
    assert idx.source_count == 2


async def test_stealth_page_reader_fallback_chain() -> None:
    reader = StealthPageReader()
    src = OmniSource(
        source_id="s-stealth",
        url="https://blocked.example.com/article",
        title="Blocked Article",
        platform="Web",
        domain="blocked.example.com",
        snippet="Short fallback snippet.",
    )
    sem = asyncio.Semaphore(2)
    long_body = "Clean article content about multi-agent orchestration. " * 20

    class _FakeJinaResp:
        status_code = 200
        text = long_body

    with patch.object(
        connectors_omni, "safe_fetch", new=AsyncMock(side_effect=RuntimeError("403"))
    ), patch.object(
        connectors_omni, "_curl_cffi_fetch_sync", return_value=None
    ), patch.object(
        connectors_omni.httpx.AsyncClient,
        "get",
        new=AsyncMock(return_value=_FakeJinaResp()),
    ):
        out = await reader.read(src, sem)
    assert out.read_mode == "jina_reader"
    assert "multi-agent orchestration" in out.full_text


async def test_reddit_deep_extracts_top_comments() -> None:
    search_payload = {
        "data": {
            "children": [
                {
                    "data": {
                        "id": "abc123",
                        "title": "How are you orchestrating agents in prod?",
                        "permalink": "/r/LocalLLaMA/comments/abc123/test/",
                        "selftext": "We moved away from fragile loops.",
                        "score": 42,
                    }
                }
            ]
        }
    }
    comments_payload = [
        {},
        {
            "data": {
                "children": [
                    {
                        "data": {
                            "body": "Postgres queue with fencing tokens solved zombie workers.",
                            "score": 19,
                        }
                    },
                    {
                        "data": {
                            "body": "Always verify verbatim quotes before storing claims.",
                            "score": 12,
                        }
                    },
                ]
            }
        },
    ]

    class _FakeResp:
        def __init__(self, payload: object) -> None:
            self._payload = payload
            self.status_code = 200

        def json(self) -> object:
            return self._payload

    async def _fake_get(url: str, **_kwargs: object) -> _FakeResp:
        if "search.json" in url:
            return _FakeResp(search_payload)
        return _FakeResp(comments_payload)

    with patch.object(
        connectors_omni.httpx.AsyncClient, "get", new=AsyncMock(side_effect=_fake_get)
    ):
        results = await connectors_omni.discover_reddit_deep("agent orchestration", max_threads=2)
    assert len(results) >= 1
    assert "fencing tokens" in results[0].full_text
    assert "verbatim quotes" in results[0].full_text


def test_telegram_strips_visual_chart_mermaid_and_splits_sections() -> None:
    md = (
        "## Executive Summary\n"
        "Verified facts show **strong adoption**.\n\n"
        "```nexus-visual\n"
        '{"type":"kpi_grid","title":"Coverage","items":[{"label":"Sources","value":"18"}]}\n'
        "```\n\n"
        "```nexus-chart\n"
        '{"type":"bar","title":"Platforms","labels":["YouTube","Reddit"],'
        '"series":[{"name":"Sources","values":[10,4]}]}\n'
        "```\n\n"
        "```mermaid\n"
        'flowchart TD\n  A["Start"] --> B["End"]\n'
        "```\n"
    )
    rendered = markdown_to_telegram_html(md)
    assert '"kpi_grid"' not in rendered
    assert '"series"' not in rendered
    assert "flowchart TD" not in rendered
    assert "Coverage" in rendered
    assert "Sources: 18" in rendered
    assert "YouTube: 10" in rendered
    assert "[Visual diagram available in Web App]" in rendered

    huge = "\n\n".join(f"<b>Section {i}</b>\n" + ("word " * 400) for i in range(6))
    chunks = _chunk_text(huge, limit=3900)
    assert len(chunks) > 1
    assert all(len(c) <= 3900 for c in chunks)


def test_filter_relevant_sources_drops_offtopic_and_classifies_platforms() -> None:
    raw = [
        connectors_omni.OmniSource(
            source_id="yt1",
            title="Lauren Tan on Agentic AI Orchestration",
            url="https://www.youtube.com/watch?v=abc",
            platform="Web",  # intentionally wrong to verify reclassification
            domain="youtube.com",
            snippet="Discusses poteto and pstack workflows.",
        ),
        connectors_omni.OmniSource(
            source_id="yt2",
            title="AI Agents Fundamentals In 21 Minutes",
            url="https://www.youtube.com/watch?v=xyz",
            platform="YouTube",
            domain="youtube.com",
            snippet="Generic beginner tutorial about LangChain.",
        ),
        connectors_omni.OmniSource(
            source_id="rd1",
            title="Discussion of Lauren Tan's pstack talk",
            url="https://www.reddit.com/r/LocalLLaMA/comments/1/test/",
            platform="Web",
            domain="reddit.com",
            snippet="People tried poteto-mode.",
        ),
        connectors_omni.OmniSource(
            source_id="rd2",
            title="Best pizza in Tokyo",
            url="https://www.reddit.com/r/food/comments/2/pizza/",
            platform="Reddit",
            domain="reddit.com",
            snippet="Neapolitan dough.",
        ),
        connectors_omni.OmniSource(
            source_id="gh1",
            title="poteto/pstack",
            url="https://github.com/poteto/pstack",
            platform="Web",
            domain="github.com",
            snippet="Agentic workflow stack.",
        ),
    ]
    kept = connectors_omni.filter_relevant_sources(
        raw, ["lauren tan", "poteto", "pstack"], topic_keywords="agentic ai"
    )
    assert [s.source_id for s in kept] == ["yt1", "rd1", "gh1"]
    assert [s.platform for s in kept] == ["YouTube", "Reddit", "GitHub"]
    assert all(s.relevance_scope == "PRIMARY" for s in kept)


def test_strip_meta_visuals_blocks_meta_and_keeps_topic_visuals() -> None:
    md = (
        "## Executive Summary\nDirect answer here.\n\n"
        "```nexus-visual\n"
        '{"type":"kpi_grid","title":"Evidence Coverage Snapshot",'
        '"items":[{"label":"RAM Passages","value":"152"}]}\n'
        "```\n\n"
        "```nexus-chart\n"
        '{"type":"bar","title":"Sources Read by Platform",'
        '"labels":["YouTube"],"series":[{"values":[10]}]}\n'
        "```\n\n"
        "```mermaid\n"
        'flowchart TD\n  A["STORM Planner"] --> B["Omnichannel Harvest"]\n'
        "```\n\n"
        "```nexus-visual\n"
        '{"type":"framework_steps","title":"pstack 5-Step Workflow",'
        '"items":[{"step":1,"title":"Contract"}]}\n'
        "```\n\n"
        "```mermaid\n"
        'flowchart TD\n  A["Overnight Contract"] --> B["Arena Verification"]\n'
        "```\n"
    )
    cleaned = swarm.strip_meta_visuals(md)
    assert "Evidence Coverage Snapshot" not in cleaned
    assert "Sources Read by Platform" not in cleaned
    assert "STORM Planner" not in cleaned
    assert "pstack 5-Step Workflow" in cleaned
    assert "Overnight Contract" in cleaned


def test_context_follow_ups_never_echo_broken_prefix() -> None:
    fqs = swarm._context_follow_ups([], "Break down exact workflow step-by-step")
    assert len(fqs) == 3
    for fq in fqs:
        assert "for Break down" not in fq
        assert "about Break down" not in fq


async def test_agent_reach_bridge_doctor_and_read_signatures() -> None:
    bridge = connectors_omni.AgentReachBridge()
    bridge._bin = "agent-reach"
    calls: list[list[str]] = []

    def _fake_run(args: list[str], *, timeout_sec: float = 12.0) -> dict[str, object]:
        _ = timeout_sec
        calls.append(args)
        if args == ["doctor"]:
            return {
                "ok": True,
                "result": {
                    "version": "1.6.3",
                    "channels": [
                        {"channel": "github", "status": "unverified"},
                        {"channel": "youtube", "status": "unverified"},
                        {"channel": "reddit", "status": "not_added"},
                    ],
                },
            }
        return {"ok": True, "items": [{"content": "Clean article body. " * 15}]}

    with patch.object(bridge, "_run_json_sync", side_effect=_fake_run):
        info = await bridge.doctor(force=True)
        txt = await bridge.read_url("https://example.com/post")

    assert info["installed"] is True
    assert info["active_channels"] == ["github", "youtube"]
    assert txt is not None and "Clean article body" in txt
    assert calls[0] == ["doctor"]
    assert calls[1] == ["read", "https://example.com/post"]


def test_agent_reach_json_parser_handles_leading_noise_and_statuses() -> None:
    noisy = (
        "WARNING: startup telemetry line\n"
        '{"ok": true, "result": {"version": "1.6.3", "channels": ['
        '{"channel": "web", "status": "ready"},'
        '{"channel": "github", "status": "unverified"},'
        '{"channel": "reddit", "status": "not_added"},'
        '{"channel": "twitter", "status": "needs_login"}]}}'
    )
    parsed = connectors_omni._parse_agent_reach_json(noisy)
    assert parsed is not None
    assert parsed["ok"] is True
    assert parsed["result"]["version"] == "1.6.3"
    assert "ready" not in connectors_omni._UNAVAILABLE_STATUSES
    assert "unverified" not in connectors_omni._UNAVAILABLE_STATUSES
    assert "not_added" in connectors_omni._UNAVAILABLE_STATUSES
    assert "needs_login" in connectors_omni._UNAVAILABLE_STATUSES


def test_visual_director_weave_injects_all_topic_visuals() -> None:
    base_md = (
        "## Executive Summary\n\n"
        "Lauren Tan ships high-velocity code by verifying runtime behavior first.\n\n"
        "## Core Workflow\n\n"
        "Agents work inside isolated threads and prove artifacts work live.\n"
    )
    vis = swarm.VisualDirectorOutput(
        hero_takeaways=[
            {"label": "Scale", "value": "11,000+ PRs/mo", "detail": "reported output"},
            {"label": "Agents", "value": "30+ concurrent", "detail": "isolated windows"},
            {"label": "Doctrine", "value": "Trust-First", "detail": "runtime proof"},
        ],
        framework_visual={
            "type": "framework_steps",
            "title": "Trust-First Agent Loop",
            "items": [
                {"step": 1, "title": "Plan", "detail": "define contract"},
                {"step": 2, "title": "Verify", "detail": "prove live"},
            ],
        },
        mermaid_diagram='flowchart TD\n  A["Plan"] --> B["Execute"] --> C["Verify"]',
        data_chart={
            "type": "bar",
            "title": "PR Composition",
            "labels": ["Infra/Refactor", "New Features"],
            "series": [{"name": "Share %", "values": [80, 20]}],
        },
    )
    out = swarm._weave_visuals_into_dossier(base_md, vis)
    assert "Key Takeaways" in out
    assert "11,000+ PRs/mo" in out
    assert "Trust-First Agent Loop" in out
    assert "```mermaid" in out
    assert "PR Composition" in out
    # Confirm meta-visual ban still preserves all topic visuals.
    assert "Trust-First Agent Loop" in swarm.strip_meta_visuals(out)


async def test_openai_compat_auto_continues_on_finish_reason_length() -> None:
    from nexus.gateway.adapters.openai_compat import OpenAICompatAdapter

    class _FakeResp:
        def __init__(self, content: str, finish_reason: str) -> None:
            self.status_code = 200
            self.headers: dict[str, str] = {}
            self._content = content
            self._fr = finish_reason

        def json(self) -> dict[str, object]:
            return {
                "choices": [
                    {
                        "message": {"content": self._content},
                        "finish_reason": self._fr,
                    }
                ],
                "usage": {"prompt_tokens": 100, "completion_tokens": 200},
            }

    class _FakeClient:
        def __init__(self) -> None:
            self.calls = 0

        async def post(self, *_args: object, **_kwargs: object) -> _FakeResp:
            self.calls += 1
            if self.calls == 1:
                return _FakeResp("First half of the report...", "length")
            return _FakeResp("and the complete ending sentence.", "stop")

        async def aclose(self) -> None:
            return None

    fake = _FakeClient()
    adapter = OpenAICompatAdapter(
        base_urls={"nim:glm_flash": "https://example.com/v1"},
        api_key_envs={"nim:glm_flash": None},
        client=fake,  # type: ignore[arg-type]
    )
    res = await adapter.invoke(
        provider_key="nim:glm_flash",
        model_family="glm",
        model_slug="z-ai/glm-5.3-flash",
        prompt="Write long dossier",
        max_output_tokens=10000,
    )
    assert fake.calls == 2
    assert "First half of the report..." in res.content
    assert "complete ending sentence." in res.content
    assert res.finish_reason == "stop"


def test_normalize_visual_fences_promotes_json_and_deduplicates() -> None:
    md = (
        "## Overview\n\n"
        "```json\n"
        '{"type": "framework_steps", "title": "pstack Loop",'
        ' "steps": [{"step": 1, "title": "Plan"}]}\n'
        "```\n\n"
        "```json\n"
        '{"type": "framework_steps", "title": "pstack Loop",'
        ' "steps": [{"step": 1, "title": "Plan"}]}\n'
        "```\n\n"
        "```json\n"
        '{"type": "nexus-chart", "chartType": "bar", "title": "PR Mix", '
        '"data": {"labels": ["Infra", "Features"], "values": [80, 20]}}\n'
        "```\n\n"
        "```json\n"
        '{"type": "kpi_grid", "title": "Metrics", "kpis": [{"metric": "PRs", "target": "11k"}]}\n'
        "```\n"
    )
    out = swarm.normalize_visual_fences(md)
    assert "```json" not in out
    assert out.count('"title": "pstack Loop"') == 1
    assert "```nexus-visual" in out
    assert "```nexus-chart" in out


def test_mermaid_newline_escape_sanitization() -> None:
    raw = 'flowchart TD\n  A["Plan\\nContract"] --> B["Run\\nVerify"]'
    out = swarm.normalize_visual_fences(f"```mermaid\n{raw}\n```")
    assert "\\n" not in out
    assert "Plan<br/>Contract" in out
    assert "Run<br/>Verify" in out


def test_normalize_visual_fences_canonicalizes_alternate_keys() -> None:
    md = (
        "## Architecture\n\n"
        "```json\n"
        '{"type": "framework_steps", "title": "Agent Loop", '
        '"phases": [{"phase": "Plan", "purpose": "define contract"}]}\n'
        "```\n\n"
        "```json\n"
        '{"type": "comparison_cards", "title": "Old vs New", '
        '"columns": [{"name": "Legacy", "points": ["manual review"]}]}\n'
        "```\n\n"
        "```json\n"
        '{"type": "nexus-chart", "chartType": "bar", "title": "Counts", '
        '"items": [{"name": "Infra", "count": 80}, {"name": "Features", "count": 20}]}\n'
        "```\n"
    )
    out = swarm.normalize_visual_fences(md)
    assert "```json" not in out
    assert '"label": "Plan"' in out or '"phase": "Plan"' not in out
    assert '"cards":' in out
    assert '"bullets":' in out
    assert '"series":' in out


def test_strip_empty_sections_removes_orphan_headings() -> None:
    md = (
        "## Executive Summary\n\nSolid grounded intro.\n\n"
        "## Quantitative Reality Check\n\n"
        "## Core Workflow\n\nSteps go here.\n\n"
        "## Empty Tail\n"
    )
    cleaned = swarm.strip_empty_sections(md)
    assert "## Quantitative Reality Check" not in cleaned
    assert "## Empty Tail" not in cleaned
    assert "## Executive Summary" in cleaned
    assert "## Core Workflow" in cleaned
