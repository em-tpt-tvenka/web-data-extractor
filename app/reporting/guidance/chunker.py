"""Heading-aware word-count chunking with overlap, for the retrieval index.

Plain word-count windows, not a tokenizer-exact budget: good enough to bound
embedding request size and keep chunks topically coherent (chunk boundaries
respect block/heading edges first, splitting mid-block only when a single
block alone exceeds the chunk size).
"""

from __future__ import annotations

from dataclasses import dataclass

from app.reporting.guidance.parser import Block


@dataclass(frozen=True)
class Chunk:
    heading_path: str
    text: str
    chunk_index: int


def chunk_blocks(blocks: list[Block], *, chunk_words: int, overlap_words: int) -> list[Chunk]:
    chunks: list[Chunk] = []
    heading = ""
    words: list[str] = []

    def emit(heading_path: str, text_words: list[str]) -> None:
        if text_words:
            chunks.append(Chunk(heading_path, " ".join(text_words), len(chunks)))

    for block in blocks:
        block_words = block.text.split()
        if words and len(words) + len(block_words) > chunk_words:
            emit(heading, words)
            words = words[-overlap_words:] if overlap_words else []
        # Always re-point at this block's heading, even when carried-over
        # overlap words remain: a chunk mixing a block's tail with the next
        # block's start is labeled by the block it is mostly about.
        heading = block.heading_path
        words.extend(block_words)
        while len(words) > chunk_words:
            emit(heading, words[:chunk_words])
            words = words[chunk_words - overlap_words:] if overlap_words < chunk_words else []
    emit(heading, words)
    return chunks
