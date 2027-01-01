"""HTML-first arXiv helper and selective PDF figure vision parser (ephemeral temp dir)."""

from __future__ import annotations

import re
import tempfile
from pathlib import Path
from typing import Any
from uuid import UUID

import fitz  # pymupdf
import httpx
import trafilatura

from nexus.gateway.service import InferenceGateway
from nexus.ingest.http_safe import safe_fetch
from nexus.schemas.core import GatewayRequest

_FIGURE_TABLE_RE = re.compile(r"\b(?:Figure|Table)\s+\d+\b", re.IGNORECASE)


async def fetch_arxiv_html_text(
    arxiv_id: str,
    *,
    client: httpx.AsyncClient | None = None,
) -> str | None:
    """Attempt HTML-first extraction from arxiv.org/html/{id} to avoid PDF OCR."""
    clean_id = arxiv_id.removeprefix("arxiv:").strip()
    url = f"https://arxiv.org/html/{clean_id}"
    try:
        res = await safe_fetch(url, client=client)
        if res.status_code != 200 or not res.content:
            return None
        html = res.content.decode("utf-8", errors="replace")
        extracted = trafilatura.extract(html, include_tables=True, url=url)
        return extracted.strip() if extracted else None
    except Exception:
        return None


async def parse_pdf_with_selective_vision(
    pdf_bytes: bytes,
    *,
    gateway: InferenceGateway | None = None,
    tenant_id: UUID | None = None,
    max_vision_pages: int = 4,
    dpi: int = 150,
) -> dict[str, Any]:
    """Extract text via pymupdf and selectively rasterize ONLY figure/table pages."""
    text_pages: list[str] = []
    figure_page_indices: list[int] = []
    rasterized_pngs: list[tuple[int, bytes]] = []
    vision_analyses: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory(prefix="nexus_pdf_") as tmp_dir:
        pdf_path = Path(tmp_dir) / "input.pdf"
        pdf_path.write_bytes(pdf_bytes)

        doc = fitz.open(str(pdf_path))
        try:
            for idx in range(len(doc)):
                page = doc[idx]
                page_text = page.get_text("text") or ""
                text_pages.append(page_text)

                has_images = len(page.get_images(full=False)) > 0
                has_caption = bool(_FIGURE_TABLE_RE.search(page_text))
                if (has_images or has_caption) and len(figure_page_indices) < max_vision_pages:
                    figure_page_indices.append(idx)
                    pix = page.get_pixmap(dpi=dpi)
                    png_bytes = pix.tobytes("png")
                    rasterized_pngs.append((idx, png_bytes))
        finally:
            doc.close()

    if gateway is not None and tenant_id is not None:
        for page_idx, png_bytes in rasterized_pngs:
            req = GatewayRequest(
                tenant_id=tenant_id,
                task_class="pdf_vision",
                priority_lane="P1_SCHEDULED_BRIEF",
                prompt=(
                    f"Describe charts, figures, and tables on PDF page {page_idx + 1} "
                    f"(image bytes={len(png_bytes)})."
                ),
                est_tokens=512,
            )
            resp = await gateway.invoke(req)
            vision_analyses.append(
                {
                    "page_index": page_idx,
                    "png_bytes_len": len(png_bytes),
                    "provider_key": resp.provider_key,
                    "summary": resp.content,
                }
            )

    return {
        "page_count": len(text_pages),
        "full_text": "\n\n".join(text_pages),
        "figure_page_indices": figure_page_indices,
        "rasterized_pages": len(rasterized_pngs),
        "vision_analyses": vision_analyses,
    }
