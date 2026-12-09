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
from app.processing.collection_splitter import split_records
from app.schemas.record import SocialMentionRecord
from app.schemas.record import SOCIAL_ONLY_FIELDS, SocialMentionRecord, is_social_platform
from app.schemas.record import STANDARD_SOCIAL_RECORD, SocialMentionRecord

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
_EXTRA_FIELD_PLATFORMS = {"instagram"}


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


def _template_columns(template: dict, prefix: str = "") -> list[str]:
    """Dotted leaf paths of a standard-record template; nested lists of
    objects (media, brands, reviews, ...) stay one JSON column."""
    columns: list[str] = []
    for key, child in template.items():
        col = f"{prefix}.{key}" if prefix else key
        if isinstance(child, dict):
            columns.extend(_template_columns(child, col))
        else:
            columns.append(col)
    return columns


# Twitter (standard social record) columns, in the agreed schema order.
_STANDARD_SOCIAL_COLUMNS: list[str] = [
    c for c in _template_columns(STANDARD_SOCIAL_RECORD) if c != "reviews"
]
_STANDARD_REVIEW_COLUMNS: list[str] = _template_columns(STANDARD_SOCIAL_RECORD["reviews"][0])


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
        """Write the job's records to local files. Each format can be chosen per
        job; None falls back to settings (export_json / export_excel; CSV off).

        ``records`` may be SocialMentionRecord objects or already-dumped
        dicts (STORE-7: the orchestrator dumps .to_mongo() once and passes
        the same dicts here, to record_repository, and to
        collections_repository instead of each re-dumping the same record)."""
        paths: dict[str, str] = {}
        requested_formats = set((output_options or {}).get("formats") or [])
        use_requested_formats = bool(output_options and requested_formats)
        export_json = "json" in requested_formats if use_requested_formats else settings.export_json
        export_excel = "excel" in requested_formats if use_requested_formats else settings.export_excel
        export_csv = "csv" in requested_formats
        is_twitter = platform == "twitter"
        if is_twitter:
            # Same deliverables as every other platform: JSON + Excel always
            # (CSV additionally when the request asks for it).
            export_json, export_excel = True, True
        if not (export_json or export_excel or export_csv):
        want_json = settings.export_json if json_file is None else json_file
        want_excel = settings.export_excel if excel is None else excel
        want_csv = bool(csv_file)
        if not (want_json or want_excel or want_csv):
            return paths

        target = self.platform_dir(platform)
        target.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        # Timestamp first so sorting by name == sorting by time (newest last);
        # then the searched product for readability; job id keeps it unique.
        parts = [_safe(platform), stamp, _slug(label), _safe(run_id)]
        stem = "_".join(p for p in parts if p)

        dicts = [r.to_mongo() for r in records]
        if (
            not is_twitter
            and output_options
            and not output_options.get("include_scraping_timestamp", True)
        ):
            for data in dicts:
                (data.get("source") or {}).pop("collected_at", None)
                (data.get("provenance") or {}).pop("ingestion_timestamp", None)
                (data.get("lifecycle") or {}).pop("first_seen_at", None)
                (data.get("lifecycle") or {}).pop("last_seen_at", None)
        dicts = [r.to_mongo() if isinstance(r, SocialMentionRecord) else r for r in records]
        if is_social_platform(platform):
            columns = _RECORD_COLUMNS + (_extra_columns(dicts) if platform in _EXTRA_FIELD_PLATFORMS else [])
        else:  # e-commerce: no empty social-only columns (engagement, followers, hashtags...)
            social = tuple(f"{b}.{f}" for b, f in SOCIAL_ONLY_FIELDS)
            columns = [c for c in _RECORD_COLUMNS if not c.startswith(social)]

        if want_json:
            # A single JSON file per job: the full normalized records (the
            # "full-record array" reference format) with embedded reviews.
            # The DB still writes products/retailers/reviews/social_users to
            # their own tables via the splitter; when social-platform users are
            # present we also export a dedicated *_users.json file.
            try:
                paths["json"] = self._write_json(target / f"{stem}.json", dicts)
                social_users = split_records(dicts).get("social_users") or []
                if social_users:
                    paths["users_json"] = self._write_json(target / f"{stem}_users.json", social_users)
            except Exception as exc:
                _log.error("event=export_json_failed platform=%s run_id=%s error=%s",
                           platform, run_id, exc)
                if output_options is not None:
                    raise

        if want_excel:
        if export_excel:
            try:
                paths["excel"] = self._write_excel(
                    target / f"{stem}.xlsx",
                    dicts,
                    columns=_STANDARD_SOCIAL_COLUMNS if is_twitter else None,
                    review_sheet=is_twitter,
                )
                paths["excel"] = self._write_excel(target / f"{stem}.xlsx", dicts, columns)
            except Exception as exc:
                _log.error("event=export_excel_failed platform=%s run_id=%s error=%s",
                           platform, run_id, exc)
                if output_options is not None:
                    raise

        if export_csv:
            try:
                paths["csv"] = self._write_csv(
                    target / f"{stem}.csv",
                    dicts,
                    columns=_STANDARD_SOCIAL_COLUMNS if is_twitter else None,
                )
            except Exception as exc:
                _log.error("event=export_csv_failed platform=%s run_id=%s error=%s",
                           platform, run_id, exc)
                if output_options is not None:
                    raise

        if want_csv:
            try:
                paths["csv"] = self._write_csv(target / f"{stem}.csv", dicts, columns)
            except Exception as exc:
                _log.error("event=export_csv_failed platform=%s run_id=%s error=%s",
                           platform, run_id, exc)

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
    def _write_excel(
        path: Path,
        dicts: list[dict],
        columns: list[str] | None = None,
        review_sheet: bool = False,
    ) -> str:
        columns = columns or _RECORD_COLUMNS
    def _write_csv(path: Path, dicts: list[dict], columns: list[str] | None = None) -> str:
        """Same columns as the Excel sheet. utf-8-sig so Excel shows emoji /
        non-Latin text correctly; nested values are JSON strings."""
        columns = columns or _RECORD_COLUMNS
        with path.open("w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(["product_name", *columns])
            for data in dicts:
                row = [_product_name(data), *(_get_by_path(data, col) for col in columns)]
                writer.writerow(["" if v is None else
                                 (v if isinstance(v, (str, int, float, bool))
                                  else json.dumps(v, ensure_ascii=False, default=str))
                                 for v in row])
        return str(path)

    @staticmethod
    def _write_excel(path: Path, dicts: list[dict], columns: list[str] | None = None) -> str:
        columns = columns or _RECORD_COLUMNS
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
        if review_sheet:
            # One row per embedded review/comment, linked back to its record.
            rs = wb.create_sheet(title="reviews")
            rs.freeze_panes = "A2"
            rs.append(["record_id", "source_item_id", "source_url", *_STANDARD_REVIEW_COLUMNS])
            for data in dicts:
                source = data.get("source") or {}
                for review in data.get("reviews") or []:
                    rs.append([
                        _excel_cell(data.get("_id")),
                        _excel_cell(source.get("source_item_id")),
                        _excel_cell(source.get("source_url")),
                        *(_excel_cell(_get_by_path(review, col)) for col in _STANDARD_REVIEW_COLUMNS),
                    ])
        wb.save(path)
        return str(path)

    @staticmethod
    def _write_csv(path: Path, dicts: list[dict], columns: list[str] | None = None) -> str:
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
                    "'" + value if isinstance(value, str) and value.startswith(("=", "+", "-", "@"))
                    else value
                    for value in values
                ])
        return str(path)
