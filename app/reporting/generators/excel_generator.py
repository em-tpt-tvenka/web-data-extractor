"""Multi-sheet Excel workbook for a report (openpyxl, already a project dep)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from app.core.logging import get_logger
from app.reporting.constants import (
    PRICING_SUMMARY_TYPES,
    SECTION_AFTERSALES,
    SECTION_AVAILABILITY,
    SECTION_BRAND_COMPARISON,
    SECTION_CATEGORY,
    SECTION_CHANNEL_MIX,
    SECTION_COMPLAINT,
    SECTION_ENGAGEMENT_KPIS,
    SECTION_EXECUTIVE_SUMMARY,
    SECTION_INFLUENCER_VOICE,
    SECTION_MEDIA_VOICE,
    SECTION_OUTLOOK,
    SECTION_PRICE_COMPARISON,
    SECTION_PROMOTION,
    SECTION_RECOMMENDATIONS,
    SECTION_RISK,
    SECTION_SCORECARD,
    SECTION_SELLER_COMPARISON,
    SECTION_SENTIMENT,
    SECTION_TOPIC,
    SECTION_WHITESPACE,
)
from app.reporting.library import is_module_handler, module_key, resolve_module
from app.reporting.schemas.report_summary import ReportSummary

_log = get_logger("reporting.excel")

_HEADER_FILL = PatternFill("solid", fgColor="1F2430")
_HEADER_FONT = Font(bold=True, color="FFFFFF")
_TITLE_FONT = Font(bold=True, size=14, color="1F2430")
_WRAP = Alignment(wrap_text=True, vertical="top")


def _sheet(wb: Workbook, title: str):
    ws = wb.create_sheet(title=title[:31])
    return ws


def _table(ws, headers: list[str], rows: list[list[Any]], start_row: int = 1) -> int:
    for c, h in enumerate(headers, start=1):
        cell = ws.cell(row=start_row, column=c, value=h)
        cell.fill = _HEADER_FILL
        cell.font = _HEADER_FONT
    for r, row in enumerate(rows, start=start_row + 1):
        for c, val in enumerate(row, start=1):
            cell = ws.cell(row=r, column=c, value=val)
            if isinstance(val, str) and len(val) > 40:
                cell.alignment = _WRAP
    for c, h in enumerate(headers, start=1):
        width = max(len(str(h)), *(len(str(row[c - 1])) for row in rows)) if rows else len(str(h))
        ws.column_dimensions[get_column_letter(c)].width = min(max(width + 2, 10), 60)
    ws.freeze_panes = ws.cell(row=start_row + 1, column=1)
    if rows:
        ws.auto_filter.ref = f"A{start_row}:{get_column_letter(len(headers))}{start_row + len(rows)}"
    return start_row + len(rows) + 2


class ExcelReportGenerator:
    def generate(self, summary: ReportSummary, insights: list[dict], path: str | Path,
                 sections: list[dict]) -> str:
        """``sections``: the report's configured sections in order (see
        ``SectionCatalogService.sections_for_run``). The overview / KPI index
        and data-quality sheets are always written; every other sheet comes
        from a configured section's handler, once even if two sections share
        a handler."""
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        wb = Workbook()
        wb.remove(wb.active)

        s = summary
        # sheet key -> writer; each section handler lists the sheets it owns.
        writers = {
            "pricing": lambda: self._pricing_sheet(wb, s),
            "availability": lambda: self._availability_sheet(wb, s),
            "sellers": lambda: self._seller_sheet(wb, s),
            "executive": lambda: self._executive(wb, s, insights),
            "kpi": lambda: self._kpi(wb, s),
            "brands": lambda: self._brands(wb, s),
            "sentiment": lambda: self._sentiment(wb, s),
            "topics": lambda: self._topics(wb, s),
            "products": lambda: self._products(wb, s),
            "platforms": lambda: self._platforms(wb, s),
            "complaints": lambda: self._complaints(wb, s),
            "risks": lambda: self._risks(wb, s),
            "engagement": lambda: self._engagement(wb, s),
            "channels": lambda: self._channels(wb, s),
            "influencers": lambda: self._influencers(wb, s),
            "promotions": lambda: self._promotions(wb, s),
            "aftersales": lambda: self._aftersales(wb, s),
            "whitespace": lambda: self._whitespace(wb, s),
            "outlook": lambda: self._outlook(wb, s),
            "media": lambda: self._media_voice(wb, s),
            "recommendations": lambda: self._recommendations(wb, insights),
        }
        if summary.summary_type in PRICING_SUMMARY_TYPES:
            self._pricing_overview(wb, s)
            self._kpi(wb, s)
            written = {"kpi"}
            sheets_of = {
                SECTION_PRICE_COMPARISON: ["pricing"],
                SECTION_AVAILABILITY: ["availability"],
                SECTION_SELLER_COMPARISON: ["sellers"],
            }
        else:
            self._overview(wb, s)
            written = set()
            sheets_of = {
                SECTION_EXECUTIVE_SUMMARY: ["executive"],
                SECTION_SCORECARD: ["kpi"],
                SECTION_BRAND_COMPARISON: ["brands"],
                SECTION_SENTIMENT: ["sentiment"],
                SECTION_CATEGORY: ["topics", "products", "platforms"],
                SECTION_TOPIC: ["topics"],
                SECTION_COMPLAINT: ["complaints"],
                SECTION_RISK: ["risks"],
                SECTION_ENGAGEMENT_KPIS: ["engagement"],
                SECTION_CHANNEL_MIX: ["channels"],
                SECTION_INFLUENCER_VOICE: ["influencers"],
                SECTION_PROMOTION: ["promotions"],
                SECTION_AFTERSALES: ["aftersales"],
                SECTION_WHITESPACE: ["whitespace"],
                SECTION_OUTLOOK: ["outlook"],
                SECTION_MEDIA_VOICE: ["media"],
                SECTION_RECOMMENDATIONS: ["recommendations"],
            }

        for sec in sections or []:
            handler = sec.get("handler")
            if is_module_handler(handler):
                if f"lib:{module_key(sec)}" not in written:
                    written.add(f"lib:{module_key(sec)}")
                    self._library_sheet(wb, s, sec, insights)
                continue
            keys = sheets_of.get(handler)
            if keys is None:
                _log.warning("event=section_not_rendered section=%s handler=%s",
                             sec.get("section_id"), sec.get("handler"))
                continue
            for key in keys:
                # A sheet two sections share (topics: category + topic) is
                # written once -- openpyxl would otherwise add a renamed copy.
                if key not in written:
                    written.add(key)
                    writers[key]()

        self._quality(wb, s)
        wb.save(path)
        return str(path)

    # ── sheets ────────────────────────────────────────────────────────────

    def _library_sheet(self, wb, s: ReportSummary, sec: dict, insights: list[dict]) -> None:
        """One sheet per module-library section: KPIs (with definitions),
        the result table, findings and method notes."""
        module_id = module_key(sec)
        lib = resolve_module(sec)
        if lib is None:
            return
        res = (s.module_results or {}).get(module_id) or {}
        title = re.sub(r"[\\/?*\[\]:]", " ", sec.get("name") or lib.name).strip() or module_id
        if title[:31] in wb.sheetnames:
            title = f"{title[:27]} ({len(wb.sheetnames)})"
        ws = _sheet(wb, title)
        ws.cell(row=1, column=1, value=sec.get("name") or lib.name).font = _TITLE_FONT
        ws.cell(row=2, column=1, value=sec.get("description") or lib.description).alignment = _WRAP
        if res.get("status") != "ok":
            ws.cell(row=4, column=1, value="Not enough data for this analysis: "
                    + (res.get("reason") or "the analysis was not computed for this summary"))
            return
        defs = {m.metric_id: m.description for m in lib.metrics}
        nxt = _table(ws, ["Metric", "Value", "Unit", "Definition"],
                     [[k["label"], k.get("value"), k.get("unit", ""), defs.get(k["metric_id"], "")]
                      for k in res.get("kpis") or []], start_row=4)
        table = res.get("table") or {}
        if table.get("rows"):
            ws.cell(row=nxt, column=1, value=table.get("title")).font = Font(bold=True)
            nxt = _table(ws, table["columns"], table["rows"], start_row=nxt + 1)
        points = [i for i in insights if i.get("section") == module_id]
        if points:
            nxt = _table(ws, ["Finding", "Observation", "Implication"],
                         [[p.get("title"), p.get("observation"), p.get("business_implication")]
                          for p in points], start_row=nxt)
        notes = [[f"Example: {e.get('text')}"] for e in res.get("evidence") or []]
        notes += [[f"Method: {n}"] for n in res.get("notes") or []]
        notes.append([f"Records analysed: {res.get('records_analysed', 0)}"])
        _table(ws, ["Notes"], notes, start_row=nxt)
        ws.freeze_panes = None

    def _executive(self, wb, s: ReportSummary, insights: list[dict]) -> None:
        ws = _sheet(wb, "Executive Summary")
        ws.cell(row=1, column=1, value="Executive Summary").font = _TITLE_FONT
        cov = s.data_coverage
        meta = [
            ["Reviews analysed", cov.total_reviews],
            ["Products", cov.total_products],
            ["Brands", cov.brands],
            ["Platforms", cov.platforms],
            ["Date range", f"{s.filters.start_date or 'all'} to {s.filters.end_date or 'all'}"],
            ["Net sentiment", s.sentiment_summary.net_sentiment],
        ]
        nxt = _table(ws, ["Metric", "Value"], meta, start_row=3)
        exec_points = [i for i in insights if i.get("section") == SECTION_EXECUTIVE_SUMMARY]
        rows = [[p.get("title"), p.get("observation"), p.get("business_implication"),
                 p.get("source"), p.get("validation_status")] for p in exec_points]
        _table(ws, ["Finding", "Observation", "Implication", "Source", "Status"], rows, start_row=nxt)

    def _overview(self, wb, s: ReportSummary) -> None:
        ws = _sheet(wb, "Overview")
        ws.cell(row=1, column=1, value="Report scope & coverage").font = _TITLE_FONT
        cov = s.data_coverage
        meta = [
            ["Reviews analysed", cov.total_reviews],
            ["Unique reviews", cov.unique_reviews],
            ["Products", cov.total_products],
            ["Brands", cov.brands],
            ["Platforms", cov.platforms],
            ["Date range", f"{s.filters.start_date or 'all'} to {s.filters.end_date or 'all'}"],
        ]
        _table(ws, ["Metric", "Value"], meta, start_row=3)

    def _risks(self, wb, s: ReportSummary) -> None:
        ws = _sheet(wb, "Risk Watch")
        rows = [[r.theme, r.category, r.volume, r.negative_share_pct, r.growth_qoq_pct,
                 r.zone, r.rationale] for r in s.risk_summary]
        _table(ws, ["Theme", "Category", "Volume", "Negative share %", "Growth QoQ %",
                    "Zone", "Rationale"], rows)

    def _kpi(self, wb, s: ReportSummary) -> None:
        ws = _sheet(wb, "KPI Metrics")
        rows = [[k, v] for k, v in sorted(s.metric_index.items())]
        _table(ws, ["metric_id", "value"], rows)

    def _brands(self, wb, s: ReportSummary) -> None:
        ws = _sheet(wb, "Brand Comparison")
        rows = [[b.brand, b.mentions, b.share_of_voice_pct, b.net_sentiment,
                 b.positive_pct, b.negative_pct, b.average_rating] for b in s.brand_metrics]
        _table(ws, ["Brand", "Mentions", "Share of voice %", "Net sentiment",
                    "Positive %", "Negative %", "Avg rating"], rows)

    def _sentiment(self, wb, s: ReportSummary) -> None:
        ws = _sheet(wb, "Sentiment Analysis")
        ss = s.sentiment_summary
        rows = [
            ["Positive", ss.positive, ss.positive_pct],
            ["Negative", ss.negative, ss.negative_pct],
            ["Neutral", ss.neutral, ss.neutral_pct],
            ["Mixed", ss.mixed, ss.mixed_pct],
            ["Unclassified", ss.unclassified, "-"],
            ["Net sentiment", ss.net_sentiment, "-"],
            ["Average rating", ss.average_rating, "-"],
        ]
        _table(ws, ["Class", "Count", "% of classified"], rows)

    def _topics(self, wb, s: ReportSummary) -> None:
        ws = _sheet(wb, "Topic Analysis")
        rows = [[t.theme, t.category, t.mentions, t.share_pct, t.net_sentiment,
                 t.dominant_sentiment] for t in s.topic_summary]
        _table(ws, ["Theme", "Category", "Mentions", "Share %", "Net sentiment",
                    "Dominant"], rows)

    def _products(self, wb, s: ReportSummary) -> None:
        ws = _sheet(wb, "Product Analysis")
        rows = [[p.product_name, p.brand, p.platform, p.reviews, p.net_sentiment,
                 p.average_rating] for p in s.product_summary]
        _table(ws, ["Product", "Brand", "Platform", "Reviews", "Net sentiment",
                    "Avg rating"], rows)

    def _platforms(self, wb, s: ReportSummary) -> None:
        ws = _sheet(wb, "Platform Analysis")
        rows = [[p.platform, p.reviews, p.net_sentiment, p.positive_pct, p.negative_pct,
                 p.average_rating] for p in s.platform_summary]
        _table(ws, ["Platform", "Reviews", "Net sentiment", "Positive %", "Negative %",
                    "Avg rating"], rows)

    def _complaints(self, wb, s: ReportSummary) -> None:
        ws = _sheet(wb, "Complaint Analysis")
        rows = [[c.category, c.count, c.share_of_complaints_pct] for c in s.complaint_summary]
        _table(ws, ["Category", "Count", "Share of complaints %"], rows)

    def _engagement(self, wb, s: ReportSummary) -> None:
        ws = _sheet(wb, "Engagement KPIs")
        es = s.engagement_summary
        rows = [
            ["Total posts", es.total_posts], ["Total likes", es.total_likes],
            ["Total comments", es.total_comments], ["Total shares", es.total_shares],
            ["Total views", es.total_views],
            ["Avg. engagement per post", es.average_engagement_per_post],
            ["Engagement rate %", es.engagement_rate_pct],
        ]
        _table(ws, ["Metric", "Value"], rows)

    def _channels(self, wb, s: ReportSummary) -> None:
        ws = _sheet(wb, "Social Channel Mix")
        rows = [[c.platform, c.posts, c.share_of_posts_pct, c.likes, c.comments,
                 c.shares, c.net_sentiment, c.average_engagement_per_post]
                for c in s.channel_summary]
        _table(ws, ["Platform", "Posts", "Share of posts %", "Likes", "Comments",
                    "Shares", "Net sentiment", "Avg. engagement/post"], rows)

    def _influencers(self, wb, s: ReportSummary) -> None:
        ws = _sheet(wb, "Influencer Voice")
        inf = s.influencer_summary
        meta = [
            ["Influencer posts", inf.influencer_posts],
            ["Influencer share %", inf.influencer_share_pct],
            ["Verified posts", inf.verified_posts],
            ["Verified share %", inf.verified_share_pct],
        ]
        nxt = _table(ws, ["Metric", "Value"], meta, start_row=3)
        rows = [[m.tier, m.posts, m.total_followers, m.net_sentiment] for m in inf.by_tier]
        _table(ws, ["Tier", "Posts", "Total followers", "Net sentiment"], rows, start_row=nxt)

    def _promotions(self, wb, s: ReportSummary) -> None:
        ws = _sheet(wb, "Promotion Analysis")
        rows = [[p.promotion_type, p.product_count, p.review_count,
                 p.average_discount_pct, p.net_sentiment] for p in s.promotion_summary]
        _table(ws, ["Promotion type", "Products", "Reviews", "Avg discount %",
                    "Net sentiment"], rows)

    def _aftersales(self, wb, s: ReportSummary) -> None:
        ws = _sheet(wb, "After-sales (Proxy)")
        if s.aftersales_summary:
            ws.cell(row=1, column=1, value=s.aftersales_summary[0].proxy_note)
        rows = [[m.category, m.mentions, m.negative_share_pct, m.net_sentiment]
                for m in s.aftersales_summary]
        _table(ws, ["Theme", "Mentions", "Negative share %", "Net sentiment"], rows, start_row=3)

    def _whitespace(self, wb, s: ReportSummary) -> None:
        ws = _sheet(wb, "Competitive White Space")
        rows = [[g.theme, g.category, g.client_brand, g.client_mentions,
                 g.client_net_sentiment, g.competitor_mentions,
                 g.competitor_net_sentiment, g.gap_score, g.rationale]
                for g in s.whitespace_summary]
        _table(ws, ["Theme", "Category", "Client brand", "Client mentions",
                    "Client net sentiment", "Competitor mentions",
                    "Competitor net sentiment", "Gap score", "Rationale"], rows)

    def _outlook(self, wb, s: ReportSummary) -> None:
        ws = _sheet(wb, "Next-Quarter Outlook")
        ws.cell(row=1, column=1, value=s.outlook_summary.caveat)
        rows = [[p.dimension, p.period, p.projected_value, p.trailing_delta_pct,
                 p.method, p.zone, p.note] for p in s.outlook_summary.points]
        _table(ws, ["Dimension", "Period", "Projected value", "Trailing delta %",
                    "Method", "Zone", "Note"], rows, start_row=3)

    def _media_voice(self, wb, s: ReportSummary) -> None:
        ws = _sheet(wb, "Media & News Voice")
        ms = s.media_summary
        meta = [
            ["Total mentions", ms.total_mentions], ["Net sentiment", ms.net_sentiment],
            ["Positive %", ms.positive_pct], ["Negative %", ms.negative_pct],
            ["Top keyword", ms.top_keyword], ["Top keyword mentions", ms.top_keyword_mentions],
        ]
        nxt = _table(ws, ["Metric", "Value"], meta, start_row=3)
        rows = [[src.source_name, src.mentions, src.share_of_mentions_pct, src.net_sentiment]
                for src in ms.by_source]
        _table(ws, ["Source", "Mentions", "Share %", "Net sentiment"], rows, start_row=nxt)

    def _recommendations(self, wb, insights: list[dict]) -> None:
        ws = _sheet(wb, "Recommendations")
        recs = [i for i in insights if i.get("section") == SECTION_RECOMMENDATIONS]
        rows = [[r.get("title"), r.get("recommendation"), r.get("priority"),
                 r.get("impact"), r.get("effort"), r.get("success_kpi"),
                 ", ".join(r.get("supporting_metric_ids", [])), r.get("source")]
                for r in recs]
        _table(ws, ["Area", "Recommendation", "Priority", "Impact", "Effort",
                    "Success KPI", "Supporting metrics", "Source"], rows)

    # ── pricing/availability/seller domain ──────────────────────────────────

    def _pricing_overview(self, wb, s: ReportSummary) -> None:
        ws = _sheet(wb, "Overview")
        ws.cell(row=1, column=1, value="Pricing & Competitive Intelligence").font = _TITLE_FONT
        cov = s.data_coverage
        meta = [
            ["Products compared", len(s.pricing_summary)],
            ["Listings scanned", cov.total_products],
            ["Brands", cov.brands],
            ["Platforms", cov.platforms],
            ["Categories", cov.categories],
            ["Date range", f"{s.filters.start_date or 'all'} to {s.filters.end_date or 'all'}"],
        ]
        _table(ws, ["Metric", "Value"], meta, start_row=3)

    def _pricing_sheet(self, wb, s: ReportSummary) -> None:
        ws = _sheet(wb, "Price Comparison")
        rows = [[m.product_name or m.group_key, m.brand, m.listing_count, m.min_price,
                 m.max_price, m.price_spread_pct, m.cheapest_platform, m.cheapest_seller,
                 m.most_expensive_platform, m.average_discount_pct, m.currency]
                for m in s.pricing_summary]
        _table(ws, ["Product", "Brand", "Listings", "Min price", "Max price", "Spread %",
                    "Cheapest platform", "Cheapest seller", "Most expensive platform",
                    "Avg discount %", "Currency"], rows)

    def _availability_sheet(self, wb, s: ReportSummary) -> None:
        ws = _sheet(wb, "Availability")
        rows = [[m.platform, m.in_stock, m.out_of_stock, m.partially_available,
                 m.unknown, m.in_stock_pct] for m in s.availability_summary]
        _table(ws, ["Platform", "In stock", "Out of stock", "Partially available",
                    "Unknown", "In-stock %"], rows)

    def _seller_sheet(self, wb, s: ReportSummary) -> None:
        ws = _sheet(wb, "Seller Comparison")
        rows = [[m.seller, m.platform, m.listing_count, m.average_price,
                 m.price_competitiveness_pct, m.seller_rating] for m in s.seller_summary]
        _table(ws, ["Seller", "Platform", "Listings", "Avg price",
                    "Vs. group avg %", "Rating"], rows)

    def _quality(self, wb, s: ReportSummary) -> None:
        ws = _sheet(wb, "Data Quality")
        dq = s.data_quality
        is_pricing = s.summary_type in PRICING_SUMMARY_TYPES
        if is_pricing:
            nxt = 1
        else:
            rows = [
                ["Classified reviews", dq.classified_reviews],
                ["Unclassified reviews", dq.unclassified_reviews],
                ["Missing rating %", dq.missing_rating_pct],
                ["Missing text %", dq.missing_text_pct],
                ["Missing date %", dq.missing_date_pct],
                ["Missing brand %", dq.missing_brand_pct],
                ["Missing category %", dq.missing_category_pct],
            ]
            nxt = _table(ws, ["Check", "Value"], rows)
        notes = [[n] for n in dq.notes]
        notes += [["UNSUPPORTED: " + k + " — needs " + v]
                  for k, v in s.unsupported_sections.items()]
        _table(ws, ["Notes & unsupported sections"], notes, start_row=nxt)
