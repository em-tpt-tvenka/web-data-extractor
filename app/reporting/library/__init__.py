"""Module library: analytics modules defined in code that are not listed in the
report catalog until a user adds them (``+ Add module`` -> module catalog).

The registry here is the master list of library modules; each is a complete
analysis (data fields, metrics, calculation, LLM prompt, report template --
see ``base.LibraryModule``). Their catalog records (``report_sections``
with ``listed: false``) are created by migration ``0002_module_library``.
"""

from __future__ import annotations

from app.reporting.library.base import (
    LIBRARY_VERSION,
    LibraryModule,
    ModuleResult,
    metric_index_entries,
    metric_key,
    run_module,
)
from app.reporting.library.builder import CUSTOM_HANDLERS, build_custom_module
from app.reporting.library.commerce_modules import CAT_DIGITAL_SHELF, COMMERCE_MODULES
from app.reporting.library.review_modules import (
    CAT_AUDIENCE,
    CAT_EXPERIENCE,
    CAT_PRODUCT_MARKET,
    REVIEW_MODULES,
)

LIBRARY: dict[str, LibraryModule] = {m.module_id: m for m in (*REVIEW_MODULES, *COMMERCE_MODULES)}

# Catalog groups (report_modules) the library modules belong to:
# (module_id, name, description, domain, display_order)
LIBRARY_CATEGORIES = (
    (CAT_AUDIENCE, "Audience & Geography",
     "Who is talking and where: audience segments and markets.", "review", 60),
    (CAT_EXPERIENCE, "Customer Experience",
     "The end-to-end experience: journey, delivery, packaging, loyalty.", "review", 70),
    (CAT_PRODUCT_MARKET, "Product & Market Intelligence",
     "Unmet needs, emerging themes and estimated market position.", "review", 80),
    (CAT_DIGITAL_SHELF, "E-commerce & Digital Shelf",
     "Visibility, buy box, listing content, assortment and margin pressure.", "pricing", 90),
)


def get_module(module_id: str | None) -> LibraryModule | None:
    return LIBRARY.get(module_id or "")


CUSTOM_HANDLER_IDS = frozenset(CUSTOM_HANDLERS.values())


def is_module_handler(handler: str | None) -> bool:
    """True for sections computed by the module engine (library or custom)."""
    return handler in LIBRARY or handler in CUSTOM_HANDLER_IDS


def module_key(section: dict) -> str:
    """Key of a module section's result in ``summary.module_results`` and of
    its insights: the library module id, or the custom section's own id."""
    handler = section.get("handler")
    return handler if handler in LIBRARY else section["section_id"]


def resolve_module(section: dict) -> LibraryModule | None:
    """The runnable module behind a configured section (``sections_for_run``
    entry), or None for the built-in report handlers."""
    handler = section.get("handler")
    if handler in LIBRARY:
        return LIBRARY[handler]
    if handler in CUSTOM_HANDLER_IDS and section.get("definition"):
        return build_custom_module(section["section_id"], section["definition"])
    return None


__all__ = [
    "LIBRARY", "LIBRARY_CATEGORIES", "LIBRARY_VERSION", "LibraryModule", "ModuleResult",
    "CUSTOM_HANDLER_IDS", "get_module", "is_module_handler", "metric_index_entries", "metric_key",
    "module_key", "resolve_module", "run_module",
]
