"""Structure-aware text chunker preserving headings, code blocks, and tables."""

from __future__ import annotations

import re
from dataclasses import dataclass

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_FENCE_RE = re.compile(r"^```")


@dataclass(frozen=True)
class ChunkSpan:
    """Single chunk with verbatim character offsets into the original source text."""

    chunk_index: int
    section_path: str
    content: str
    char_start: int
    char_end: int


def _approx_tokens(text: str) -> int:
    return max(1, len(text.split()))


def _split_atomic_blocks(text: str) -> list[tuple[str, int, int, str]]:
    """Split text into atomic blocks (heading, fenced code block, table, paragraph).

    Returns tuples of (block_text, char_start, char_end, section_path).
    """
    blocks: list[tuple[str, int, int, str]] = []
    heading_stack: list[tuple[int, str]] = []
    lines = text.splitlines(keepends=True)

    offset = 0
    buf: list[str] = []
    buf_start = 0
    in_code = False

    def _section_path() -> str:
        return " > ".join(title for _, title in heading_stack)

    def _flush(end_offset: int) -> None:
        nonlocal buf
        if not buf:
            return
        raw = "".join(buf)
        stripped = raw.strip()
        if stripped:
            leading_ws = len(raw) - len(raw.lstrip())
            trailing_ws = len(raw) - len(raw.rstrip())
            blocks.append(
                (stripped, buf_start + leading_ws, end_offset - trailing_ws, _section_path())
            )
        buf = []

    for line in lines:
        line_start = offset
        offset += len(line)
        stripped_line = line.strip()

        if _FENCE_RE.match(stripped_line):
            if not buf:
                buf_start = line_start
            buf.append(line)
            in_code = not in_code
            if not in_code:
                _flush(offset)
            continue

        if in_code:
            buf.append(line)
            continue

        h_match = _HEADING_RE.match(stripped_line)
        if h_match:
            _flush(line_start)
            level = len(h_match.group(1))
            title = h_match.group(2).strip()
            heading_stack = [(lvl, t) for lvl, t in heading_stack if lvl < level]
            heading_stack.append((level, title))
            buf_start = line_start
            buf.append(line)
            _flush(offset)
            continue

        if stripped_line == "":
            _flush(line_start)
            continue

        if not buf:
            buf_start = line_start
        buf.append(line)

    _flush(offset)
    return blocks


def chunk_text(
    text: str,
    *,
    target_tokens: int = 450,
    overlap_tokens: int = 60,
) -> list[ChunkSpan]:
    """Chunk text into ~target_tokens spans with overlap while respecting block boundaries."""
    if not text.strip():
        return []

    blocks = _split_atomic_blocks(text)
    if not blocks:
        return []

    chunks: list[ChunkSpan] = []
    idx = 0
    block_idx = 0

    while block_idx < len(blocks):
        cur_blocks: list[tuple[str, int, int, str]] = []
        cur_tokens = 0
        while block_idx < len(blocks):
            blk = blocks[block_idx]
            btok = _approx_tokens(blk[0])
            if cur_blocks and (cur_tokens + btok) > target_tokens:
                break
            cur_blocks.append(blk)
            cur_tokens += btok
            block_idx += 1

        char_start = cur_blocks[0][1]
        char_end = cur_blocks[-1][2]
        content = text[char_start:char_end]
        section_path = cur_blocks[0][3]
        chunks.append(
            ChunkSpan(
                chunk_index=idx,
                section_path=section_path,
                content=content,
                char_start=char_start,
                char_end=char_end,
            )
        )
        idx += 1

        if block_idx >= len(blocks):
            break

        # Step back for token overlap without causing an infinite loop.
        overlap_acc = 0
        back = 0
        for prev in reversed(cur_blocks):
            if back >= len(cur_blocks) - 1:
                break
            overlap_acc += _approx_tokens(prev[0])
            back += 1
            if overlap_acc >= overlap_tokens:
                break
        block_idx = max(block_idx - back, block_idx - max(0, len(cur_blocks) - 1))

    return chunks
