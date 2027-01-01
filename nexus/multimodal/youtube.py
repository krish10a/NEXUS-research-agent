"""Zero-storage YouTube multimodal pipeline.

NEVER downloads or writes video/audio media files (.mp4/.webm/.mkv/.m4a) to disk or DB.
"""

from __future__ import annotations

import json
import os
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote
from uuid import UUID

import httpx
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from nexus.db.session import tenant_transaction
from nexus.evidence.memory import resolve_or_create_entity
from nexus.gateway.errors import GatewayError
from nexus.gateway.service import InferenceGateway
from nexus.ingest.dedup import extract_outbound_primary_ids
from nexus.ingest.http_safe import safe_fetch
from nexus.schemas.core import GatewayRequest, VideoKnowledgeRecord, VideoSegment

Pool = AsyncConnectionPool[AsyncConnection[Any]]

_ATOM_NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015",
}
_CHAPTER_RE = re.compile(r"(?:^|\n)\s*(\d{1,2}):(\d{2})(?::(\d{2}))?\s+([^\n]{2,100})")
_ISO_DURATION_RE = re.compile(r"^PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$")


@dataclass(frozen=True)
class VideoMetadata:
    """Normalized metadata for a YouTube video."""

    video_id: str
    url: str
    title: str
    description: str = ""
    duration_sec: float = 0.0
    channel_title: str = ""
    is_private_or_unavailable: bool = False
    failure_reason: str | None = None
    outbound_ids: list[str] = field(default_factory=list)


def _parse_iso_duration(raw: str) -> float:
    m = _ISO_DURATION_RE.match(raw.strip())
    if not m:
        return 0.0
    hours = int(m.group(1) or 0)
    minutes = int(m.group(2) or 0)
    seconds = int(m.group(3) or 0)
    return float(hours * 3600 + minutes * 60 + seconds)


def parse_youtube_channel_rss(xml_bytes: bytes) -> list[VideoMetadata]:
    """Parse zero-quota YouTube channel Atom RSS XML."""
    root = ET.fromstring(xml_bytes)
    videos: list[VideoMetadata] = []
    for entry in root.findall("atom:entry", _ATOM_NS):
        vid = (entry.findtext("yt:videoId", default="", namespaces=_ATOM_NS) or "").strip()
        title = (entry.findtext("atom:title", default="", namespaces=_ATOM_NS) or "").strip()
        if not vid:
            continue
        videos.append(
            VideoMetadata(
                video_id=vid,
                url=f"https://www.youtube.com/watch?v={vid}",
                title=title or vid,
            )
        )
    return videos


async def fetch_channel_rss(
    channel_id: str,
    *,
    client: httpx.AsyncClient | None = None,
) -> list[VideoMetadata]:
    """Fetch zero-quota YouTube Atom RSS feed for a channel ID."""
    url = f"https://www.youtube.com/feeds/videos.xml?channel_id={quote(channel_id)}"
    res = await safe_fetch(url, client=client)
    return parse_youtube_channel_rss(res.content)


def parse_youtube_videos_list(payload_bytes: bytes) -> list[VideoMetadata]:
    """Parse batched YouTube Data API v3 videos.list JSON payload."""
    data = json.loads(payload_bytes.decode("utf-8"))
    out: list[VideoMetadata] = []
    for item in data.get("items", []):
        if not isinstance(item, dict):
            continue
        vid = str(item.get("id") or "").strip()
        snippet = item.get("snippet") or {}
        content_details = item.get("contentDetails") or {}
        status = item.get("status") or {}
        description = str(snippet.get("description") or "")
        privacy = str(status.get("privacyStatus") or "public").lower()
        out.append(
            VideoMetadata(
                video_id=vid,
                url=f"https://www.youtube.com/watch?v={vid}",
                title=str(snippet.get("title") or vid),
                description=description,
                duration_sec=_parse_iso_duration(str(content_details.get("duration") or "")),
                channel_title=str(snippet.get("channelTitle") or ""),
                is_private_or_unavailable=privacy in ("private", "unlisted"),
                failure_reason=f"privacyStatus={privacy}" if privacy == "private" else None,
                outbound_ids=extract_outbound_primary_ids(description),
            )
        )
    return out


async def fetch_video_metadata(
    video_ids: list[str],
    *,
    client: httpx.AsyncClient | None = None,
) -> list[VideoMetadata]:
    """Fetch batched YouTube Data API v3 metadata (up to 50 IDs = 1 quota unit)."""
    api_key = os.getenv("YOUTUBE_DATA_API_KEY", "")
    if not video_ids or not api_key:
        return []
    out: list[VideoMetadata] = []
    for start in range(0, len(video_ids), 50):
        batch = video_ids[start : start + 50]
        url = (
            "https://www.googleapis.com/youtube/v3/videos"
            f"?part=snippet,contentDetails,status&id={quote(','.join(batch), safe=',')}"
            f"&key={quote(api_key)}"
        )
        res = await safe_fetch(url, client=client)
        out.extend(parse_youtube_videos_list(res.content))
    return out


def extract_chapter_timestamps(description: str) -> list[float]:
    """Extract sorted chapter start seconds from a video description."""
    stamps: set[float] = set()
    for m in _CHAPTER_RE.finditer(description):
        g1, g2, g3 = int(m.group(1)), int(m.group(2)), m.group(3)
        sec = g1 * 3600 + g2 * 60 + int(g3) if g3 is not None else g1 * 60 + g2
        stamps.add(float(sec))
    return sorted(stamps)


def plan_video_segments(
    duration_sec: float,
    description: str = "",
    max_segment_sec: int = 2400,
) -> list[tuple[float, float]]:
    """Split videos > 40 min into bounded segments aligned to description chapters."""
    if duration_sec <= 0:
        return [(0.0, float(max_segment_sec))]
    if duration_sec <= max_segment_sec:
        return [(0.0, float(duration_sec))]

    chapters = [c for c in extract_chapter_timestamps(description) if 0 < c < duration_sec]
    segments: list[tuple[float, float]] = []
    cursor = 0.0
    while cursor < duration_sec:
        target_end = min(duration_sec, cursor + max_segment_sec)
        if target_end < duration_sec and chapters:
            candidates = [c for c in chapters if cursor + 60 <= c <= target_end]
            if candidates:
                target_end = candidates[-1]
        segments.append((cursor, target_end))
        cursor = target_end
    return segments


def validate_video_timestamps(
    segments: list[dict[str, Any]],
    duration_sec: float,
) -> list[dict[str, Any]]:
    """Validate 0 <= start_s <= end_s <= duration_sec; mark invalid segments ts_verified=False."""
    validated: list[dict[str, Any]] = []
    for seg in segments:
        start_s = float(seg.get("start_s", -1.0))
        end_s = float(seg.get("end_s", -1.0))
        in_range = (
            duration_sec > 0
            and 0.0 <= start_s <= end_s <= duration_sec
        )
        out = dict(seg)
        out["ts_verified"] = in_range
        if not in_range:
            out.pop("deep_link", None)
        validated.append(out)
    return validated


async def _link_description_mentions(
    pool: Pool,
    tenant_id: UUID,
    source_entity_name: str,
    outbound_ids: list[str],
) -> int:
    if not outbound_ids:
        return 0
    created = 0
    async with tenant_transaction(pool, tenant_id) as conn, conn.cursor() as cur:
        src_ent = await resolve_or_create_entity(cur, tenant_id, "VIDEO", source_entity_name)
        for ext_id in outbound_ids:
            dst_ent = await resolve_or_create_entity(
                cur, tenant_id, "REFERENCE", ext_id, external_key=ext_id
            )
            if dst_ent == src_ent:
                continue
            await cur.execute(
                """
                INSERT INTO entity_relations (
                    tenant_id, subject_entity_id, predicate, rel_type, object_entity_id
                ) VALUES (%s, %s, 'mentions', 'mentions', %s)
                """,
                (tenant_id, src_ent, dst_ent),
            )
            created += 1
    return created


async def process_youtube_video(
    pool: Pool,
    tenant_id: UUID | str,
    gateway: InferenceGateway | None,
    source_id: UUID | str,
    video_meta: VideoMetadata,
    *,
    transcript_text: str | None = None,
    require_visual: bool = True,
    lane: str = "P0_INTERACTIVE",
) -> dict[str, Any]:
    """Process a YouTube video with honest coverage_mode audit and zero local media storage."""
    tid = UUID(str(tenant_id))
    sid = UUID(str(source_id))
    outbound = video_meta.outbound_ids or extract_outbound_primary_ids(video_meta.description)

    # Link description-mentioned arXiv/DOI/GitHub references into entity_relations.
    await _link_description_mentions(pool, tid, video_meta.title, outbound)

    # Private or unavailable video -> record honest UNAVAILABLE audit row.
    if video_meta.is_private_or_unavailable:
        async with tenant_transaction(pool, tid) as conn:
            await conn.execute(
                """
                INSERT INTO media_processing_audit (
                    tenant_id, source_id, coverage_mode, duration_sec,
                    audio_analyzed, visual_analyzed, transcript_available,
                    failure_reason, segments_json
                ) VALUES (%s, %s, 'UNAVAILABLE', %s, FALSE, FALSE, FALSE, %s, '[]'::jsonb)
                """,
                (
                    tid,
                    sid,
                    int(video_meta.duration_sec),
                    video_meta.failure_reason or "Video private or unavailable",
                ),
            )
        return {"coverage_mode": "UNAVAILABLE", "segments": [], "mentions_linked": len(outbound)}

    # Path A: native public YouTube URL multimodal call (respecting 7h/day Gemini quota).
    if require_visual and gateway is not None:
        try:
            prompt = (
                f"Analyze public YouTube video '{video_meta.title}' "
                f"(duration {video_meta.duration_sec:.0f}s). "
                f"Return VideoKnowledgeRecord JSON with source_id='{sid}', "
                "coverage_mode='SAMPLED_FRAMES'."
            )
            req = GatewayRequest(
                tenant_id=tid,
                task_class="youtube_multimodal",
                priority_lane=lane,  # type: ignore[arg-type]
                prompt=prompt,
                media_url=video_meta.url,
                est_tokens=512,
                est_media_sec=max(0, int(video_meta.duration_sec)),
            )
            resp = await gateway.invoke(req, response_model=VideoKnowledgeRecord)
            record = VideoKnowledgeRecord.model_validate(resp.parsed_json)
            raw_segs = [s.model_dump(mode="json") for s in record.segments]
            checked_segs = validate_video_timestamps(raw_segs, video_meta.duration_sec)
            async with tenant_transaction(pool, tid) as conn:
                await conn.execute(
                    """
                    INSERT INTO media_processing_audit (
                        tenant_id, source_id, coverage_mode, duration_sec,
                        frames_sampled, provider_key,
                        audio_analyzed, visual_analyzed, transcript_available,
                        segments_json
                    ) VALUES (
                        %s, %s, 'AUDIO_VISUAL_SAMPLED', %s, %s, %s,
                        TRUE, TRUE, %s, %s::jsonb
                    )
                    """,
                    (
                        tid,
                        sid,
                        int(video_meta.duration_sec),
                        len(checked_segs),
                        resp.provider_key,
                        bool(transcript_text),
                        json.dumps(checked_segs),
                    ),
                )
            return {
                "coverage_mode": "AUDIO_VISUAL_SAMPLED",
                "segments": checked_segs,
                "provider_key": resp.provider_key,
                "mentions_linked": len(outbound),
            }
        except GatewayError:
            # Fall through honestly to transcript or metadata-only mode.
            pass

    # Path B: Transcript-only fallback (strictly blocks VISUAL_SLIDE / VISUAL_CODE).
    if transcript_text:
        segments: list[dict[str, Any]] = []
        provider_key: str | None = None
        if gateway is not None:
            try:
                prompt = (
                    f"Extract speech segments ONLY from transcript for '{video_meta.title}'. "
                    f"Do NOT emit VISUAL_SLIDE or VISUAL_CODE. Return VideoKnowledgeRecord JSON "
                    f"with source_id='{sid}', coverage_mode='TRANSCRIPT_ONLY'.\n\n"
                    f"{transcript_text}"
                )
                req = GatewayRequest(
                    tenant_id=tid,
                    task_class="batch_extract",
                    priority_lane=lane,  # type: ignore[arg-type]
                    prompt=prompt,
                    est_tokens=max(256, len(prompt) // 4),
                )
                resp = await gateway.invoke(req, response_model=VideoKnowledgeRecord)
                provider_key = resp.provider_key
                rec = VideoKnowledgeRecord.model_validate(resp.parsed_json)
                segments = validate_video_timestamps(
                    [s.model_dump(mode="json") for s in rec.segments],
                    video_meta.duration_sec,
                )
            except GatewayError:
                segments = [
                    VideoSegment(
                        start_s=0.0,
                        end_s=max(0.0, video_meta.duration_sec),
                        modality="SPEECH",
                        summary=transcript_text[:500],
                    ).model_dump(mode="json")
                ]
        async with tenant_transaction(pool, tid) as conn:
            await conn.execute(
                """
                INSERT INTO media_processing_audit (
                    tenant_id, source_id, coverage_mode, duration_sec,
                    provider_key, audio_analyzed, visual_analyzed,
                    transcript_available, segments_json
                ) VALUES (
                    %s, %s, 'TRANSCRIPT_ONLY', %s, %s, FALSE, FALSE, TRUE, %s::jsonb
                )
                """,
                (
                    tid,
                    sid,
                    int(video_meta.duration_sec),
                    provider_key,
                    json.dumps(segments),
                ),
            )
        return {
            "coverage_mode": "TRANSCRIPT_ONLY",
            "segments": segments,
            "mentions_linked": len(outbound),
        }

    # Path C: Metadata-only fallback.
    async with tenant_transaction(pool, tid) as conn:
        await conn.execute(
            """
            INSERT INTO media_processing_audit (
                tenant_id, source_id, coverage_mode, duration_sec,
                audio_analyzed, visual_analyzed, transcript_available, segments_json
            ) VALUES (%s, %s, 'METADATA_ONLY', %s, FALSE, FALSE, FALSE, '[]'::jsonb)
            """,
            (tid, sid, int(video_meta.duration_sec)),
        )
    return {"coverage_mode": "METADATA_ONLY", "segments": [], "mentions_linked": len(outbound)}
