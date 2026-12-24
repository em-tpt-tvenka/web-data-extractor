"""Draft a structured report spec from a parsed document.

Always returns a usable (possibly empty) draft -- never raises -- so a
document with no configured LLM, or an LLM failure, still gets a document
record an operator can review and author a spec for manually. The draft is
never auto-approved (see GuidanceSpecRepository.approve): it only becomes
usable guidance once a human approves it.
"""

from __future__ import annotations

from app.reporting.guidance.parser import Block

_MAX_WORDS = 6000


def _document_excerpt(blocks: list[Block]) -> str:
    lines: list[str] = []
    words = 0
    for block in blocks:
        line = f"[{block.heading_path}] {block.text}"
        lines.append(line)
        words += len(line.split())
        if words >= _MAX_WORDS:
            break
    return "\n".join(lines)


_SCHEMA = {
    "type": "object",
    "properties": {
        "sections": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "render_mode": {"type": "string"},
                    "required": {"type": "boolean"},
                    "repeat_over": {"type": "string"},
                },
                "required": ["name"],
            },
        },
        "kpi_definitions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "formula": {"type": "string"},
                    "denominator": {"type": "string"},
                    "eligibility_rule": {"type": "string"},
                },
                "required": ["name", "formula"],
            },
        },
        "methodology_notes": {"type": "string"},
    },
    "required": ["sections", "kpi_definitions", "methodology_notes"],
}

_PROMPT = """\
You are drafting a report SPECIFICATION from an approved reference report/\
template document. Extract structure and methodology ONLY -- never copy any \
numeric example or illustrative figure from the document into your answer; \
those are not real data.

For each section the document shows: its name, whether it is narrated by an \
LLM over computed metrics ("llm") or must be rendered exactly as the \
document's own fixed text with no model involved ("verbatim" -- use this \
for glossary/methodology/appendix-style content), whether it is required \
(the report is incomplete without it) or optional, and "repeat_over" (a \
dimension such as "category" or "brand" if the document repeats this section \
once per value of that dimension; leave empty otherwise).

For each KPI the document defines: its name, its formula in words (e.g. \
"brand mentions divided by total mentions of all tracked brands, same \
period"), its denominator rule if distinct from the formula, and any \
eligibility rule (e.g. duplicates excluded, a minimum sample size).

methodology_notes: the document's own stated data-collection, cleaning, \
validation and limitation caveats, condensed to a few sentences, in its own \
words -- never invented.

DOCUMENT (report_type: {report_type}):
{excerpt}

Respond with JSON only, matching this schema:
{schema}
"""


def _clean(value: str | None) -> str | None:
    value = (value or "").strip()
    return value or None


async def extract_spec_draft(report_type: str, blocks: list[Block]) -> dict:
    from app.reporting.llm.factory import get_provider_chain  # noqa: PLC0415

    empty = {"sections": [], "kpi_definitions": [], "methodology_notes": ""}
    chain = [p for p in get_provider_chain(None) if p.name != "fallback"]
    if not chain or not blocks:
        return empty

    prompt = _PROMPT.format(
        report_type=report_type, excerpt=_document_excerpt(blocks), schema=_SCHEMA)
    for provider in chain:
        try:
            raw = await provider.generate_structured(prompt, _SCHEMA)
        except Exception:  # noqa: BLE001 - try the next provider, then give up to empty
            continue
        sections = [{
            "name": s.get("name", "").strip(),
            "render_mode": "verbatim" if s.get("render_mode") == "verbatim" else "llm",
            "required": bool(s.get("required")),
            "repeat_over": _clean(s.get("repeat_over")),
            "handler_id": None,
            "parameters": {},
            "verbatim_text": None,
        } for s in raw.get("sections") or [] if s.get("name", "").strip()]
        kpis = [{
            "name": k.get("name", "").strip(),
            "formula": k.get("formula", "").strip(),
            "denominator": _clean(k.get("denominator")),
            "eligibility_rule": _clean(k.get("eligibility_rule")),
            "notes": None,
        } for k in raw.get("kpi_definitions") or [] if k.get("name", "").strip() and k.get("formula", "").strip()]
        return {
            "sections": sections, "kpi_definitions": kpis,
            "methodology_notes": (raw.get("methodology_notes") or "").strip(),
        }
    return empty
