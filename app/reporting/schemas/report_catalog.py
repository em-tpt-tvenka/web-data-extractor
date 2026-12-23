"""API models for the report module/section catalog and per-report sections."""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, Field, field_validator

_ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,63}$")


def _check_id(value: str) -> str:
    if not _ID_RE.match(value or ""):
        raise ValueError("must be 2-64 chars: lowercase letters, digits and '_', starting with a letter")
    return value


# ── catalog: modules ─────────────────────────────────────────────────────────

class ModuleCreate(BaseModel):
    module_id: str
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=500)
    domain: str = Field(description="'review' or 'pricing': the data its sections read")
    display_order: int = 0
    is_active: bool = True

    _id_ok = field_validator("module_id")(_check_id)


class ModuleUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    display_order: int | None = None
    is_active: bool | None = None


# ── catalog: sections ────────────────────────────────────────────────────────

class SectionConfig(BaseModel):
    """A section's analysis configuration: ``settings`` the handler honours
    (e.g. max_points, show_charts) and, for a catalog entry the data cannot
    back, the reason it is unsupported."""
    settings: dict[str, Any] = Field(default_factory=dict)
    unsupported_reason: str | None = None


class SectionCreate(BaseModel):
    section_id: str
    module_id: str
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=500)
    handler: str = Field(description="Registered analysis handler id (GET /reports/handlers)")
    display_order: int = 0
    featured: bool = False
    config: SectionConfig = Field(default_factory=SectionConfig)
    is_active: bool = True

    _id_ok = field_validator("section_id")(_check_id)


class SectionUpdate(BaseModel):
    module_id: str | None = None
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    handler: str | None = None
    display_order: int | None = None
    featured: bool | None = None
    config: SectionConfig | None = None
    is_active: bool | None = None


# ── per-report sections ──────────────────────────────────────────────────────

class ReportSectionsAdd(BaseModel):
    section_ids: list[str] = Field(min_length=1, max_length=100)
    # Optional per-section settings for the sections being added.
    settings: dict[str, dict[str, Any]] = Field(default_factory=dict)


class ReportSectionUpdate(BaseModel):
    display_order: int | None = None
    settings: dict[str, Any] | None = None


class ReportSectionsReorder(BaseModel):
    section_ids: list[str] = Field(min_length=1, description="The report's sections, in the new order")


class NewSectionRequest(BaseModel):
    """A new report category (UI: "section"), created together with the
    module that needs it -- never on its own."""
    name: str = Field(min_length=3, max_length=80)
    description: str = Field(default="", max_length=400)


class CustomModuleRequest(BaseModel):
    """``+ Add module``: what the user typed. ``report_type`` (or ``domain``)
    says which data the module analyses. ``new_section``: only when the
    module is related to no existing section (the preview's ``placement`` is
    null) -- the section is created with this module as its first one."""
    name: str = Field(min_length=3, max_length=80)
    goal: str = Field(default="", max_length=600)
    report_type: str | None = None
    domain: str | None = None
    new_section: NewSectionRequest | None = None
