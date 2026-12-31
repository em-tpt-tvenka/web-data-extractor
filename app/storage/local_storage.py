from __future__ import annotations

import csv
import json
import re
import types
import typing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from pydantic import BaseModel

from app.core.config import settings
from app.core.logging import get_logger
from app.schemas.record import (
    SOCIAL_ONLY_FIELDS,
    SocialMentionRecord,
    is_social_platform,
)

_log = get_logger("local_storage")

_EXCEL_CELL_LIMIT = 32_767

def _safe(part: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", str(part or "unknown")).strip("_") or "unknown"


def _slug(text: str | None, max_len: int = 40) -> str:
    """Short, lowercase, filename-friendly label, e.g. 'Stainless Steel Bottle'
    -> 'stainless-steel-bottle'. Empty string when there is nothing usable."""
    slug = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return slug[:max_len].rstrip("-")


def _unwrap_optional(annotation: Any) -> Any:
    if typing.get_origin(annotation) in (typing.Union, types.UnionType):
        non_none = [a for a in typing.get_args(annotation) if a is not type(None)]
        if len(non_none) == 1:
            return non_none[0]
    return annotation

def _is_model(tp: Any) -> bool:
    return isinstance(tp, type) and issubclass(tp, BaseModel)

def _schema_columns(model_cls: type[BaseModel], prefix: str = "") -> list[str]:
    columns: list[str] = []
    for name, field in model_cls.model_fields.items():
        key = field.alias or name
        col = f"{prefix}.{key}" if prefix else key
        inner = _unwrap_optional(field.annotation)
        if _is_model(inner):
            columns.extend(_schema_columns(inner, col))
        else:
            columns.append(col)
    return columns


# Columns a reader scans first, shown at the left of the sheet. Every other
# schema column follows in schema order, so no data is dropped.
_PRIORITY_COLUMNS: list[str] = [
    "record_type",
    # Duplicate-marked records are still exported, never silently dropped --
    # the content-hash dedup match has a real false-positive risk for short
    # reviews, so this column lets a reviewer filter on it themselves.
    "deduplication.duplicate_status",
    "source.source_type",
    "content.title",
    "entities.brands",
    "product_attributes.model_number",
    "commercial.price.selling_price.amount",
    "commercial.price.selling_price.currency",
    "commercial.price.original_price.amount",
    "commercial.price.discount_percentage",
    "metrics.rating.value",
    "metrics.review_count",
    "metrics.engagement.views",
    "metrics.engagement.likes",
    "metrics.engagement.comments",
    "commercial.availability.status",
    "entities.user.display_name",
    "entities.user.username",
    "entities.user.profile_url",
    "entities.user.follower_count",
    "author.display_name",
    "content.text",
    "source.source_url",
    "source.collected_at",
]


def _ordered_columns(schema_columns: list[str]) -> list[str]:
    front = [c for c in _PRIORITY_COLUMNS if c in schema_columns]
    return front + [c for c in schema_columns if c not in front]


# Computed once: the canonical Excel column order for every exported record.
_RECORD_COLUMNS: list[str] = _ordered_columns(_schema_columns(SocialMentionRecord))

# Platforms whose records carry useful extra (non-schema) fields - sentiment,
# content types, influencer tier... - that get their own spreadsheet columns.
_EXTRA_FIELD_PLATFORMS = {"instagram", "twitter"}


def _extra_columns(dicts: list[dict]) -> list[str]:
    """Dotted paths present in the data but not in the schema columns
    (nested dicts only; lists stay one JSON cell)."""
    known = set(_RECORD_COLUMNS)
    found: dict[str, None] = {}

    def walk(node: dict, prefix: str) -> None:
        for k, v in node.items():
            path = f"{prefix}.{k}" if prefix else k
            if path in known:
                continue
            if isinstance(v, dict) and v:
                walk(v, path)
            elif not any(path.startswith(c + ".") for c in known):
                found.setdefault(path, None)

    for d in dicts:
        walk(d, "")
    return list(found)


def _get_by_path(data: dict, dotted: str) -> Any:
    current: Any = data
    for part in dotted.split("."):
        if not isinstance(current, dict):
            return None
        current = current.get(part)
        if current is None:
            return None
    return current


def _product_name(data: dict) -> str | None:
    """Name of the product a record is about. For reviews ``content.title`` is
    the review headline, so read it from ``entities.products`` instead."""
    for product in _get_by_path(data, "entities.products") or []:
        if isinstance(product, dict) and product.get("product_name"):
            return product["product_name"]
    return None


def _excel_cell(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        text = value
    else:
        text = json.dumps(value, ensure_ascii=False, default=str)
    if isinstance(text, str) and len(text) > _EXCEL_CELL_LIMIT:
        text = text[: _EXCEL_CELL_LIMIT - 1] + "…"
    return text

class LocalStorage:
    def __init__(self, base_dir: str | None = None) -> None:
        self.base_dir = Path(base_dir or settings.export_dir)

    def platform_dir(self, platform: str) -> Path:
        return self.base_dir / _safe(platform)

    def export_records(
        self,
        platform: str,
        run_id: str,
        records: list[SocialMentionRecord | dict],
        label: str | None = None,
        *,
        json_file: bool | None = None,
        excel: bool | None = None,
        csv_file: bool | None = None,
        output_options: dict[str, Any] | None = None,
    ) -> dict[str, str]:
        """Write the job's records to local files: one JSON and one Excel
        workbook (plus CSV when asked for).

        Formats: ``output_options["formats"]`` wins when given; otherwise the
        per-job ``json_file`` / ``excel`` / ``csv_file`` flags (social request
        ``storage``), each falling back to settings (export_json /
        export_excel; CSV off). The same rules apply to every platform.

        ``records`` may be SocialMentionRecord objects or already-dumped
        dicts (STORE-7: the orchestrator dumps .to_mongo() once and passes
        the same dicts here, to record_repository, and to
        collections_repository instead of each re-dumping the same record)."""
        paths: dict[str, str] = {}
        requested_formats = set((output_options or {}).get("formats") or [])
        if requested_formats:
            want_json = "json" in requested_formats
            want_excel = "excel" in requested_formats
            want_csv = "csv" in requested_formats
        else:
            want_json = settings.export_json if json_file is None else json_file
            want_excel = settings.export_excel if excel is None else excel
            want_csv = bool(csv_file)
        if not (want_json or want_excel or want_csv):
            return paths
        # Failures are re-raised only when the request explicitly chose formats.
        strict = output_options is not None

        target = self.platform_dir(platform)
        target.mkdir(parents=True, exist_ok=True)
        # A job_id is re-exported more than once if this job attempt was
        # redispatched after an earlier one already wrote files here -- a
        # Celery task redelivered after its worker died mid-run
        # (task_acks_late + task_reject_on_worker_lost) runs this whole
        # export step again for the exact same run_id once it completes
        # properly, even though app.orchestrator.engine's try_claim_run
        # already stopped the two attempts from scraping concurrently. Each
        # write stamps a fresh timestamp and never overwrote the previous
        # one, so a stale (often empty/partial, from the interrupted first
        # attempt) file sat right next to the real one under the same
        # job_id forever, looking like two different scrapes. Only the
        # latest attempt's export is ever meaningful, so earlier ones for
        # this exact run_id are removed before writing the new ones.
        run_suffix = f"_{_safe(run_id)}"
        for stale in target.glob(f"{_safe(platform)}_*{run_suffix}.*"):
            if stale.stem.endswith(run_suffix):
                try:
                    stale.unlink()
                    _log.info("event=stale_export_removed platform=%s run_id=%s file=%s",
                              platform, run_id, stale.name)
                except OSError as exc:
                    _log.warning("event=stale_export_remove_failed platform=%s run_id=%s file=%s error=%s",
                                 platform, run_id, stale.name, exc)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        # Timestamp first so sorting by name == sorting by time (newest last);
        # then the searched product for readability; job id keeps it unique.
        parts = [_safe(platform), stamp, _slug(label), _safe(run_id)]
        stem = "_".join(p for p in parts if p)

        dicts = [r.to_mongo() if isinstance(r, SocialMentionRecord) else r for r in records]
        if output_options and not output_options.get("include_scraping_timestamp", True):
            for data in dicts:
                (data.get("source") or {}).pop("collected_at", None)
                (data.get("provenance") or {}).pop("ingestion_timestamp", None)
                (data.get("lifecycle") or {}).pop("first_seen_at", None)
                (data.get("lifecycle") or {}).pop("last_seen_at", None)

        if is_social_platform(platform):
            columns = _RECORD_COLUMNS + (_extra_columns(dicts) if platform in _EXTRA_FIELD_PLATFORMS else [])
        else:  # e-commerce: no empty social-only columns (engagement, followers, hashtags...)
            social = tuple(f"{b}.{f}" for b, f in SOCIAL_ONLY_FIELDS)
            columns = [c for c in _RECORD_COLUMNS if not c.startswith(social)]

        if want_json:
            # A single JSON file per job: the full normalized records (the
            # "full-record array" reference format) with embedded reviews.
            # The DB still writes products/retailers/reviews/social_users to
            # their own tables via the splitter.
            try:
                paths["json"] = self._write_json(target / f"{stem}.json", dicts)
            except Exception as exc:
                _log.error("event=export_json_failed platform=%s run_id=%s error=%s",
                           platform, run_id, exc)
                if strict:
                    raise

        if want_excel:
            try:
                paths["excel"] = self._write_excel(target / f"{stem}.xlsx", dicts, columns=columns)
            except Exception as exc:
                _log.error("event=export_excel_failed platform=%s run_id=%s error=%s",
                           platform, run_id, exc)
                if strict:
                    raise

        if want_csv:
            try:
                paths["csv"] = self._write_csv(target / f"{stem}.csv", dicts, columns=columns)
            except Exception as exc:
                _log.error("event=export_csv_failed platform=%s run_id=%s error=%s",
                           platform, run_id, exc)
                if strict:
                    raise

        if paths:
            _log.info("event=export_done platform=%s run_id=%s records=%d files=%s",
                      platform, run_id, len(records), list(paths))
        return paths

    @staticmethod
    def _write_json(path: Path, payload: Any) -> str:
        with path.open("w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2, default=str)
        return str(path)

    @staticmethod
    def _write_excel(path: Path, dicts: list[dict], columns: list[str] | None = None) -> str:
        columns = columns or _RECORD_COLUMNS
        # "reviews" is a list of embedded comment/review dicts, not a scalar
        # schema leaf - as a single column it would be one unreadable JSON
        # blob per row. Given its own normalized sheet below instead.
        columns = [c for c in columns if c != "reviews"]
        wb = Workbook(write_only=True)
        ws = wb.create_sheet(title="records")
        ws.freeze_panes = "A2"  # keep the header row visible while scrolling
        # Excel-only convenience column first; the rest mirror the record schema.
        ws.append(["product_name", *columns])
        for data in dicts:
            ws.append([
                _excel_cell(_product_name(data)),
                *(_excel_cell(_get_by_path(data, col)) for col in columns),
            ])
        if any(d.get("reviews") for d in dicts):
            rs = wb.create_sheet(title="reviews")
            rs.append(["record_id", "source_item_id", "source_url", "reviewer_name",
                      "rating", "review_text", "posted_date", "like_count"])
            for data in dicts:
                src = data.get("source") or {}
                for r in data.get("reviews") or []:
                    rs.append([
                        _excel_cell(data.get("_id")), _excel_cell(src.get("source_item_id")),
                        _excel_cell(src.get("source_url")), _excel_cell(r.get("reviewer_name")),
                        _excel_cell(r.get("rating")), _excel_cell(r.get("review_text")),
                        _excel_cell(r.get("posted_date")), _excel_cell(r.get("like_count")),
                    ])
        wb.save(path)
        return str(path)

    @staticmethod
    def _write_csv(path: Path, dicts: list[dict], columns: list[str] | None = None) -> str:
        """Same columns as the Excel sheet. utf-8-sig so Excel shows emoji /
        non-Latin text correctly; nested values are JSON strings; cells that
        start with = + - @ are prefixed with ' so spreadsheets don't run them."""
        record_columns = columns or _RECORD_COLUMNS
        with path.open("w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(["product_name", *record_columns])
            for data in dicts:
                values = [
                    _excel_cell(_product_name(data)),
                    *(_excel_cell(_get_by_path(data, col)) for col in record_columns),
                ]
                writer.writerow([
                    "" if value is None
                    else "'" + value if isinstance(value, str) and value.startswith(("=", "+", "-", "@"))
                    else value
                    for value in values
                ])
        return str(path)
