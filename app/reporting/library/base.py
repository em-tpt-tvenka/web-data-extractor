"""Framework for library analytics modules.

A library module is a complete analysis defined in code:

* ``fields``    -- the input fields it reads from each analysed record
                   (enriched review or product listing), where each comes from
                   in the scraped collections, and the minimum share of records
                   that must carry it;
* ``metrics``   -- every metric it calculates (id, label, unit, meaning);
* ``compute``   -- the calculation over the records;
* ``prompt``    -- the analysis instructions given to the LLM when one is
                   configured (the deterministic insights from ``compute`` are
                   used otherwise);
* ``template``  -- how the result is rendered: KPI tiles, the table columns,
                   the chart.

``run_module`` checks the field requirements against the actual records,
runs the calculation and returns a ``ModuleResult`` dict, which is stored in
``report_summaries.module_results`` and rendered by the PDF / PPTX / Excel
generators.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field

# Bump when a module's calculation changes: stored results with another
# version are recomputed on the next report run.
LIBRARY_VERSION = "1"

DOMAIN_REVIEW = "review"
DOMAIN_PRICING = "pricing"


# ── definitions ─────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class FieldRequirement:
    field: str              # key on the analysed record
    label: str
    source: str             # "<collection>.<path>" it comes from (data check)
    min_coverage_pct: float = 20.0


@dataclass(frozen=True)
class MetricDef:
    metric_id: str
    label: str
    description: str
    unit: str = ""


@dataclass(frozen=True)
class ReportTemplate:
    kpis: tuple[str, ...]                      # metric ids shown as tiles
    table_title: str
    table_columns: tuple[tuple[str, str], ...]  # (row key, column label)
    chart_label_key: str | None = None          # row key used for bar labels
    chart_value_key: str | None = None          # row key used for bar values
    chart_title: str | None = None
    chart_unit: str = ""
    max_rows: int = 15


@dataclass(frozen=True)
class LibraryModule:
    module_id: str
    name: str
    category: str            # catalog module (group) id
    domain: str              # review | pricing
    summary: str             # one line: what it analyses (catalog card)
    description: str         # report intro ("what it tells the client")
    fields: tuple[FieldRequirement, ...]
    metrics: tuple[MetricDef, ...]
    template: ReportTemplate
    prompt: str
    compute: Callable[[list[dict], dict], dict] = field(repr=False, compare=False)
    method_note: str | None = None   # how the metric is derived / what it is not
    version: str = LIBRARY_VERSION   # stored results of another version are recomputed

    def metric(self, metric_id: str) -> MetricDef | None:
        return next((m for m in self.metrics if m.metric_id == metric_id), None)

    def definition(self) -> dict[str, Any]:
        """The module's full definition (data schema, metrics, prompt,
        report template), as served by the module library API."""
        t = self.template
        return {
            "module_id": self.module_id,
            "name": self.name,
            "category": self.category,
            "domain": self.domain,
            "summary": self.summary,
            "description": self.description,
            "method_note": self.method_note,
            "required_fields": [
                {"field": f.field, "label": f.label, "source": f.source,
                 "min_coverage_pct": f.min_coverage_pct} for f in self.fields],
            "metrics": [
                {"metric_id": m.metric_id, "label": m.label,
                 "description": m.description, "unit": m.unit} for m in self.metrics],
            "analysis_prompt": self.prompt,
            "report_template": {
                "kpis": list(t.kpis),
                "table": {"title": t.table_title,
                          "columns": [{"key": k, "label": lbl} for k, lbl in t.table_columns],
                          "max_rows": t.max_rows},
                "chart": ({"type": "bar", "title": t.chart_title, "label_key": t.chart_label_key,
                           "value_key": t.chart_value_key, "unit": t.chart_unit}
                          if t.chart_value_key else None),
            },
        }


class InsufficientData(Exception):
    """Raised by a compute function when the records cannot support it."""


# ── result schema ───────────────────────────────────────────────────────────

class ModuleKpi(BaseModel):
    metric_id: str
    label: str
    value: Any = None
    unit: str = ""


class ModuleTable(BaseModel):
    title: str = ""
    columns: list[str] = Field(default_factory=list)
    rows: list[list[Any]] = Field(default_factory=list)


class ModuleChart(BaseModel):
    title: str = ""
    labels: list[str] = Field(default_factory=list)
    values: list[float] = Field(default_factory=list)
    unit: str = ""


class ModulePoint(BaseModel):
    title: str
    observation: str
    business_implication: str | None = None
    supporting_metric_ids: list[str] = Field(default_factory=list)


class ModuleEvidence(BaseModel):
    record_id: str | None = None
    brand: str | None = None
    platform: str | None = None
    text: str


class ModuleResult(BaseModel):
    """``report_summaries.module_results[<module_id>]``."""
    module_id: str
    name: str
    version: str = LIBRARY_VERSION
    status: str = "ok"                    # ok | insufficient_data
    reason: str | None = None
    records_analysed: int = 0
    coverage: dict[str, float] = Field(default_factory=dict)   # field -> % of records
    kpis: list[ModuleKpi] = Field(default_factory=list)
    table: ModuleTable = Field(default_factory=ModuleTable)
    chart: ModuleChart | None = None
    insights: list[ModulePoint] = Field(default_factory=list)
    evidence: list[ModuleEvidence] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


def metric_key(module_id: str, metric_id: str) -> str:
    """The id a library metric has in ``report_summaries.metric_index``."""
    return f"lib.{module_id}.{metric_id}"


# ── runner ──────────────────────────────────────────────────────────────────

def _present(value: Any) -> bool:
    return value not in (None, "", [], {})


def field_coverage(records: list[dict], module: LibraryModule) -> dict[str, float]:
    n = len(records)
    return {f.field: (round(100.0 * sum(1 for r in records if _present(r.get(f.field))) / n, 1)
                      if n else 0.0)
            for f in module.fields}


def run_module(module: LibraryModule, records: list[dict], ctx: dict | None = None) -> dict:
    """Validate the records against the module's field requirements, run its
    calculation and shape the output by its report template."""
    coverage = field_coverage(records, module)
    result = ModuleResult(module_id=module.module_id, name=module.name, version=module.version,
                          records_analysed=len(records), coverage=coverage)
    if module.method_note:
        result.notes.append(module.method_note)

    if not records:
        result.status, result.reason = "insufficient_data", "no records matched the report filters"
        return result.model_dump()
    short = [f"{f.label} ({f.field}) is present on {coverage[f.field]}% of records, "
             f"{f.min_coverage_pct:g}% needed"
             for f in module.fields if coverage[f.field] < f.min_coverage_pct]
    if short:
        result.status, result.reason = "insufficient_data", "; ".join(short)
        return result.model_dump()

    try:
        out = module.compute(records, ctx or {})
    except InsufficientData as exc:
        result.status, result.reason = "insufficient_data", str(exc)
        return result.model_dump()

    kpi_values: dict = out.get("kpis") or {}
    for metric_id in module.template.kpis:
        m = module.metric(metric_id)
        if m is not None:
            result.kpis.append(ModuleKpi(metric_id=metric_id, label=m.label,
                                         value=kpi_values.get(metric_id), unit=m.unit))

    t = module.template
    rows: list[dict] = (out.get("rows") or [])[: t.max_rows]
    result.table = ModuleTable(
        title=t.table_title,
        columns=[label for _, label in t.table_columns],
        rows=[[r.get(k) for k, _ in t.table_columns] for r in rows],
    )
    if t.chart_value_key:
        pairs = [(str(r.get(t.chart_label_key)), r.get(t.chart_value_key)) for r in rows[:10]]
        pairs = [(lbl, float(v)) for lbl, v in pairs if isinstance(v, (int, float))]
        if pairs:
            result.chart = ModuleChart(title=t.chart_title or "", unit=t.chart_unit,
                                       labels=[p[0] for p in pairs], values=[p[1] for p in pairs])

    for p in out.get("insights") or []:
        result.insights.append(ModulePoint(
            title=p["title"], observation=p["observation"],
            business_implication=p.get("implication"),
            supporting_metric_ids=[metric_key(module.module_id, m) for m in p.get("metrics", [])
                                   if m in kpi_values],
        ))
    result.evidence = [ModuleEvidence(**e) for e in (out.get("evidence") or [])[:4]]
    result.notes.extend(out.get("notes") or [])
    return result.model_dump()


def metric_index_entries(result: dict) -> dict[str, Any]:
    return {metric_key(result["module_id"], k["metric_id"]): k["value"]
            for k in result.get("kpis") or [] if k.get("value") is not None}


# ── shared calculation helpers ──────────────────────────────────────────────

def pct(part: float, whole: float, digits: int = 1) -> float:
    return round(100.0 * part / whole, digits) if whole else 0.0


def avg(values: Iterable[float | None], digits: int = 2) -> float | None:
    vals = [float(v) for v in values if isinstance(v, (int, float))]
    return round(sum(vals) / len(vals), digits) if vals else None


def median(values: Iterable[float | None]) -> float | None:
    vals = sorted(float(v) for v in values if isinstance(v, (int, float)))
    if not vals:
        return None
    mid = len(vals) // 2
    return round(vals[mid] if len(vals) % 2 else (vals[mid - 1] + vals[mid]) / 2, 2)


def sentiment_stats(rows: list[dict]) -> dict[str, Any]:
    """Counts + positive/negative share and net sentiment over classified rows."""
    pos = sum(1 for r in rows if r.get("sentiment") == "positive")
    neg = sum(1 for r in rows if r.get("sentiment") == "negative")
    classified = sum(1 for r in rows if r.get("sentiment") in ("positive", "negative", "neutral", "mixed"))
    return {
        "count": len(rows),
        "positive_pct": pct(pos, classified),
        "negative_pct": pct(neg, classified),
        "net_sentiment": round(pct(pos, classified) - pct(neg, classified), 1),
        "average_rating": avg(r.get("rating") for r in rows),
    }


def compile_terms(terms: Iterable[str]) -> re.Pattern:
    """Word-boundary regex over phrases; a trailing ``*`` matches a prefix."""
    parts = []
    for t in terms:
        t = t.strip().lower()
        if t.endswith("*"):
            parts.append(r"\b" + re.escape(t[:-1]).replace(r"\ ", r"\s+") + r"\w*")
        else:
            parts.append(r"\b" + re.escape(t).replace(r"\ ", r"\s+") + r"\b")
    return re.compile("|".join(parts), re.IGNORECASE)


def text_of(record: dict) -> str:
    return f"{record.get('title') or ''} {record.get('text') or ''}".strip()


def group(rows: Iterable[dict], key: Callable[[dict], Any]) -> dict[Any, list[dict]]:
    out: dict[Any, list[dict]] = {}
    for r in rows:
        k = key(r)
        if k not in (None, ""):
            out.setdefault(k, []).append(r)
    return out


def evidence(rows: Iterable[dict], limit: int = 3, length: int = 220) -> list[dict]:
    out = []
    for r in rows:
        text = (r.get("text") or "").strip()
        if len(text) < 20:
            continue
        out.append({"record_id": r.get("review_id"), "brand": r.get("brand"),
                    "platform": r.get("platform"),
                    "text": text if len(text) <= length else text[:length].rsplit(" ", 1)[0] + "…"})
        if len(out) >= limit:
            break
    return out


def point(title: str, observation: str, implication: str | None, metrics: list[str]) -> dict:
    return {"title": title, "observation": observation, "implication": implication, "metrics": metrics}


def fmt_value(value: Any, unit: str = "") -> str:
    """Display form of a KPI / table value for the report generators."""
    if value is None or value == "":
        return "—"
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, float):
        text = f"{value:,.1f}" if abs(value) < 1e6 else f"{value:,.0f}"
        text = text[:-2] if text.endswith(".0") else text
    elif isinstance(value, int):
        text = f"{value:,}"
    else:
        return str(value)
    return f"{text}{unit}" if unit in ("%", "pp") else (f"{text} {unit}" if unit else text)
