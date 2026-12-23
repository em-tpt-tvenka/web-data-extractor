"""Scheduled News Monitoring configs -- the DB-driven replacement for the
``GOOGLE_NEWS_TRACKED_BRANDS`` env var. A config is created once here and
Celery beat (``news.run_scheduled_configs``) dispatches a normal
``google_news`` scraping job for it whenever it is due; it is never a
second job-orchestration path, just a second source of due work for the
existing one (see app.platforms.google_news.scheduler)."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.core.exceptions import NewsConfigNotFoundError, RequestValidationError
from app.platforms.google_news.options import GoogleNewsOptions
from app.schemas.scraping import SearchParams
from app.storage.repositories.news_search_config_repository import NewsSearchConfigRepository

router = APIRouter(prefix="/news/configs", tags=["news"])
_repo = NewsSearchConfigRepository()


class NewsConfigCreate(BaseModel):
    name: str = Field(min_length=1)
    search: SearchParams
    options: GoogleNewsOptions = Field(default_factory=GoogleNewsOptions)
    frequency: Literal["once", "6h", "daily", "weekly"] = "daily"
    tenant_id: str | None = None
    project_id: str | None = None


def _public(doc: dict) -> dict[str, Any]:
    return {
        "config_id": doc["_id"],
        "name": doc.get("name"),
        "search": doc.get("search"),
        "options": doc.get("options"),
        "frequency": doc.get("frequency"),
        "status": doc.get("status"),
        "next_run_at": doc.get("next_run_at"),
        "last_run_at": doc.get("last_run_at"),
        "last_job_id": doc.get("last_job_id"),
        "last_job_status": doc.get("last_job_status"),
        "created_at": doc.get("created_at"),
        "updated_at": doc.get("updated_at"),
    }


@router.post("", status_code=201)
async def create_config(body: NewsConfigCreate) -> dict:
    s = body.search
    if not (s.product or s.brand or s.category or s.keywords):
        raise RequestValidationError(
            "search: at least one of product, brand, category or keywords is required"
        )
    doc = await _repo.create(
        tenant_id=body.tenant_id, project_id=body.project_id, name=body.name,
        search=body.search.model_dump(), options=body.options.model_dump(),
        frequency=body.frequency,
    )
    return _public(doc)


@router.get("")
async def list_configs(tenant_id: str | None = None, project_id: str | None = None) -> list[dict]:
    docs = await _repo.list(tenant_id=tenant_id, project_id=project_id)
    return [_public(d) for d in docs]


@router.get("/{config_id}")
async def get_config(config_id: str) -> dict:
    doc = await _repo.get(config_id)
    if doc is None:
        raise NewsConfigNotFoundError(f"news config '{config_id}' not found")
    return _public(doc)


@router.post("/{config_id}/pause")
async def pause_config(config_id: str) -> dict:
    if not await _repo.set_status(config_id, "paused"):
        raise NewsConfigNotFoundError(f"news config '{config_id}' not found")
    return _public(await _repo.get(config_id))


@router.post("/{config_id}/resume")
async def resume_config(config_id: str) -> dict:
    if not await _repo.set_status(config_id, "active"):
        raise NewsConfigNotFoundError(f"news config '{config_id}' not found")
    return _public(await _repo.get(config_id))


@router.delete("/{config_id}", status_code=204)
async def delete_config(config_id: str) -> None:
    if not await _repo.delete(config_id):
        raise NewsConfigNotFoundError(f"news config '{config_id}' not found")
