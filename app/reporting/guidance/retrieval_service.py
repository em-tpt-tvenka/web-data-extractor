"""Guidance retrieval for report generation.

Two distinct lookups, by design: ``resolve_spec`` is an exact (report_type,
tenant, project) match -- mandatory sections/KPIs can never depend on
similarity ranking. ``retrieve_chunks`` is the supplementary, scope-prefiltered
search -- additional narrative context only, never a source of mandatory
structure -- semantic when a supported embedding model is configured and
enabled, falling back to lightweight keyword overlap otherwise (still
pre-filtered to the same tenant/project/report_type scope).

Semantic ranking only ever compares vectors stamped with the *currently
configured* ``guidance_embedding_model``/``guidance_embedding_dimensions`` --
a chunk embedded by a since-replaced model is treated the same as an
unembedded chunk (excluded from semantic ranking, covered by the keyword
fallback) rather than being compared against incompatible vectors.
"""

from __future__ import annotations

from app.core.config import settings
from app.reporting.guidance.embedding_client import cosine_similarity, embed_texts
from app.reporting.library.placement import tokens
from app.reporting.llm.base import LLMError
from app.reporting.repositories.guidance_repository import (
    GuidanceChunkRepository,
    GuidanceSpecRepository,
)


class GuidanceRetrievalService:
    def __init__(self) -> None:
        self.specs = GuidanceSpecRepository()
        self.chunks = GuidanceChunkRepository()

    async def resolve_spec(
        self, report_type: str, tenant_id: str | None, project_id: str | None,
    ) -> dict | None:
        if not settings.guidance_kb_enabled:
            return None
        return await self.specs.find_approved(tenant_id, project_id, report_type)

    @staticmethod
    def mandatory_handler_ids(spec: dict | None) -> set[str]:
        if not spec:
            return set()
        return {s["handler_id"] for s in spec.get("sections") or ()
                if s.get("required") and s.get("handler_id")}

    async def approved_specs_for_domain(self, domain: str) -> list[dict]:
        """Every approved spec whose report_type belongs to ``domain`` --
        domain-wide, not scoped to one tenant/project. Placement hints only
        (vocabulary, "relates to this guidance section"): never a source of
        facts, and never the mandatory-section check (that stays exact-scoped
        via ``resolve_spec``)."""
        if not settings.guidance_kb_enabled:
            return []
        from app.reporting.catalog.handlers import domain_of_summary_type  # noqa: PLC0415

        return [s for s in await self.specs.list(status="approved")
                if domain_of_summary_type(s.get("report_type") or "") == domain]

    async def retrieve_chunks(
        self, report_type: str, tenant_id: str | None, project_id: str | None, query_text: str,
    ) -> list[dict]:
        if not settings.guidance_kb_enabled:
            return []
        all_chunks = await self.chunks.for_scope(tenant_id, project_id, report_type)
        if not all_chunks:
            return []
        embedded = [
            c for c in all_chunks if c.get("embedding")
            and c.get("embedding_model") == settings.guidance_embedding_model
            and c.get("embedding_dimensions") == settings.guidance_embedding_dimensions
        ]
        if settings.guidance_semantic_retrieval_enabled and embedded:
            try:
                query_vector = (await embed_texts([query_text], is_query=True))[0]
            except LLMError:
                pass
            else:
                return self._rank_semantic(query_vector, embedded)
        # Embeddings disabled, not yet configured, or unavailable for this
        # scope's chunks: a lightweight term-overlap ranking over the same
        # scope-prefiltered candidates, no embedding model required.
        return self._rank_keyword(query_text, all_chunks)

    def _rank_semantic(self, query_vector: list[float], candidates: list[dict]) -> list[dict]:
        scored = sorted(
            ((c, cosine_similarity(query_vector, c["embedding"])) for c in candidates),
            key=lambda pair: pair[1], reverse=True,
        )
        min_score = settings.guidance_retrieval_min_score
        out: list[dict] = []
        for chunk, score in scored[:settings.guidance_retrieval_top_k]:
            if score < min_score:
                break
            out.append({"chunk_id": chunk["_id"], "heading_path": chunk["heading_path"],
                       "text": chunk["text"], "score": round(score, 3), "match": "semantic"})
        return out

    def _rank_keyword(self, query_text: str, candidates: list[dict]) -> list[dict]:
        query_tokens = set(tokens(query_text))
        if not query_tokens:
            return []
        scored = [(c, len(query_tokens & set(tokens(c["text"])))) for c in candidates]
        scored = [(c, score) for c, score in scored if score > 0]
        scored.sort(key=lambda pair: pair[1], reverse=True)
        return [{"chunk_id": c["_id"], "heading_path": c["heading_path"], "text": c["text"],
                 "score": score, "match": "keyword"} for c, score in scored[:settings.guidance_retrieval_top_k]]
