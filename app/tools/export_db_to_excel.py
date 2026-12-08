"""Export every document in the ``products`` / ``retailers`` / ``reviews``
collections (all platforms, all products) into a single multi-sheet Excel
workbook, so the whole DB can be inspected or shared as one file.

Usage (from the repo root, with the project's venv active)::

    python -m app.tools.export_db_to_excel
    python -m app.tools.export_db_to_excel --out local_data/exports/full_export.xlsx

The three sheets keep every field each collection actually has (nothing is
dropped), with the id columns that link them together first:

    Products:  platform, product_id, retailer_id, ...
    Retailers: platform, retailer_id, ...
    Reviews:   platform, product_id, review_id, review_type, ...

so a reviewer can filter Reviews by (platform, product_id) to find its
Products row, and Products by (platform, retailer_id) to find its Retailers
row.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from app.core.logging import get_logger
from app.storage.database import get_db
from app.storage.repositories.collections_repository import PRODUCTS, RETAILERS, REVIEWS

_log = get_logger("export_db_to_excel")

_HEADER_FILL = PatternFill("solid", fgColor="1F2430")
_HEADER_FONT = Font(bold=True, color="FFFFFF")
_WRAP = Alignment(wrap_text=True, vertical="top")
_MAX_CELL_LEN = 32000  # Excel's per-cell limit is 32767; leave headroom.

# Identity / most-useful columns first, in this fixed order; every other key
# the documents actually have follows, sorted alphabetically.
_PRIORITY_COLUMNS = {
    PRODUCTS: [
        "platform", "product_id", "_id", "retailer_id", "tenant_id", "project_id",
        "brand", "brands", "title", "model_number", "sku", "category", "subcategory",
        "product_type", "current_price", "original_price", "currency",
        "availability_status", "in_stock", "overall_rating", "total_ratings",
        "total_reviews", "product_url", "last_scraped_at",
    ],
    RETAILERS: [
        "platform", "retailer_id", "_id", "retailer_name", "tenant_id", "project_id",
        "marketplace", "last_scraped_at",
    ],
    REVIEWS: [
        "platform", "product_id", "review_id", "review_type", "_id", "tenant_id",
        "product_name", "reviewer_name", "reviewer_type", "rating", "title",
        "review_text", "review_date", "review_date_text", "verified_purchase",
        "helpful_votes", "country_code", "reviewer_location", "product_url",
        "duplicate_status",
    ],
}


def _flatten_cell(value: Any) -> Any:
    """Make a Mongo field Excel-safe: stringify nested dict/list values, strip
    characters openpyxl refuses to write, and cap length to Excel's limit."""
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=False, default=str)
    elif isinstance(value, datetime):
        value = value.isoformat()
    elif not isinstance(value, (str, int, float, bool)):
        value = str(value)
    if isinstance(value, str):
        value = ILLEGAL_CHARACTERS_RE.sub("", value)
        if len(value) > _MAX_CELL_LEN:
            value = value[:_MAX_CELL_LEN] + "...[truncated]"
    return value


def _ordered_columns(docs: list[dict], priority: list[str]) -> list[str]:
    all_keys: set[str] = set()
    for d in docs:
        all_keys.update(d.keys())
    rest = sorted(all_keys - set(priority))
    return [c for c in priority if c in all_keys] + rest


def _write_sheet(wb: Workbook, title: str, docs: list[dict], priority: list[str]) -> None:
    ws: Worksheet = wb.create_sheet(title=title[:31])
    if not docs:
        ws.cell(row=1, column=1, value="(no documents)")
        return
    columns = _ordered_columns(docs, priority)
    for c, h in enumerate(columns, start=1):
        cell = ws.cell(row=1, column=c, value=h)
        cell.fill = _HEADER_FILL
        cell.font = _HEADER_FONT
    for r, doc in enumerate(docs, start=2):
        for c, col in enumerate(columns, start=1):
            val = _flatten_cell(doc.get(col))
            cell = ws.cell(row=r, column=c, value=val)
            if isinstance(val, str) and len(val) > 40:
                cell.alignment = _WRAP
    for c, h in enumerate(columns, start=1):
        sample = [str(doc.get(h, ""))[:60] for doc in docs[:200]]
        width = max([len(h)] + [len(s) for s in sample])
        ws.column_dimensions[get_column_letter(c)].width = min(max(width + 2, 10), 50)
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(columns))}{len(docs) + 1}"


def _write_summary(wb: Workbook, products: list[dict], retailers: list[dict], reviews: list[dict]) -> None:
    ws = wb.create_sheet(title="Summary")
    ws.cell(row=1, column=1, value="Full DB export").font = Font(bold=True, size=14)
    ws.cell(row=2, column=1, value=f"Generated at: {datetime.now(timezone.utc).isoformat()}")
    ws.cell(row=3, column=1, value=f"Total products: {len(products)}")
    ws.cell(row=4, column=1, value=f"Total retailers: {len(retailers)}")
    ws.cell(row=5, column=1, value=f"Total reviews: {len(reviews)}")

    by_platform: dict[str, dict[str, int]] = {}
    for label, docs in (("products", products), ("retailers", retailers), ("reviews", reviews)):
        for d in docs:
            plat = d.get("platform") or "unknown"
            by_platform.setdefault(plat, {"products": 0, "retailers": 0, "reviews": 0})[label] += 1

    headers = ["platform", "products", "retailers", "reviews"]
    start = 7
    for c, h in enumerate(headers, start=1):
        cell = ws.cell(row=start, column=c, value=h)
        cell.fill = _HEADER_FILL
        cell.font = _HEADER_FONT
    for r, plat in enumerate(sorted(by_platform), start=start + 1):
        counts = by_platform[plat]
        ws.cell(row=r, column=1, value=plat)
        ws.cell(row=r, column=2, value=counts["products"])
        ws.cell(row=r, column=3, value=counts["retailers"])
        ws.cell(row=r, column=4, value=counts["reviews"])
    for c in range(1, 5):
        ws.column_dimensions[get_column_letter(c)].width = 20


async def export_all(output_path: str | Path | None = None) -> str:
    db = get_db()
    products = await db[PRODUCTS].find({}).to_list(length=None)
    retailers = await db[RETAILERS].find({}).to_list(length=None)
    reviews = await db[REVIEWS].find({}).to_list(length=None)

    _log.info("event=export_fetched products=%d retailers=%d reviews=%d",
              len(products), len(retailers), len(reviews))

    wb = Workbook()
    wb.remove(wb.active)
    _write_summary(wb, products, retailers, reviews)
    _write_sheet(wb, "Products", products, _PRIORITY_COLUMNS[PRODUCTS])
    _write_sheet(wb, "Retailers", retailers, _PRIORITY_COLUMNS[RETAILERS])
    _write_sheet(wb, "Reviews", reviews, _PRIORITY_COLUMNS[REVIEWS])

    if output_path is None:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        output_path = Path("local_data") / "exports" / f"full_db_export_{stamp}.xlsx"
    else:
        output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(output_path)
    _log.info("event=export_saved path=%s", output_path)
    return str(output_path)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=None, help="Output .xlsx path (default: local_data/exports/full_db_export_<timestamp>.xlsx)")
    args = parser.parse_args()
    path = asyncio.run(export_all(args.out))
    print(f"Wrote {path}")


if __name__ == "__main__":
    main()
