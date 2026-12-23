"""PPTX report via python-pptx. Imported lazily; ``available`` is False when
python-pptx is not installed (the service still produces PDF/Excel).

Mirrors ``pdf_generator.py``'s content and visual design almost exactly --
same sections, same chart PNGs, same ``PALETTE``, same landscape slide-deck
layout (dark cover slide with a full-bleed chevron motif, chevron section
marks, a "What it tells the client:" callout under every heading, up to 3
chevron-bulleted insights per section, numbered executive-summary cards) --
just as native PPTX slides/shapes instead of a reportlab Platypus PDF.
"""

from __future__ import annotations

import io
from datetime import datetime, timezone
from pathlib import Path

from app.core.logging import get_logger
from app.reporting.constants import (
    PALETTE,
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
from app.reporting.library import is_module_handler, module_key
from app.reporting.library.base import fmt_value
from app.reporting.schemas.report_summary import ReportSummary

_log = get_logger("reporting.pptx")

_SLIDE_W_IN = 13.333
_SLIDE_H_IN = 7.5
_MARGIN_IN = 0.6
_CONTENT_W_IN = _SLIDE_W_IN - 2 * _MARGIN_IN
# Cover text column width -- matches pdf_generator.py's _cover_col_in, keeping
# the text clear of the double-chevron motif (which starts around x=7.5in on
# this slide geometry).
_COVER_COL_IN = 6.3

_FONT_HEADING = "Poppins SemiBold"
_FONT_BODY = "Carlito"


def _hx(value: str) -> str:
    return value.lstrip("#")


class PptxReportGenerator:
    def __init__(self) -> None:
        try:
            self._load()
            self.available = True
        except Exception as exc:  # pragma: no cover
            _log.warning("event=python_pptx_unavailable error=%s", exc)
            self.available = False

    def _load(self) -> None:
        from pptx import Presentation  # noqa: PLC0415
        from pptx.util import Inches, Pt  # noqa: PLC0415
        self._Presentation = Presentation
        self._Inches = Inches
        self._Pt = Pt

    # ── public ───────────────────────────────────────────────────────────

    def generate(self, summary: ReportSummary, insights: list[dict],
                 charts: dict[str, bytes], path: str | Path, title: str,
                 sections: list[dict]) -> str:
        """``sections``: the report's configured sections in order (see
        ``SectionCatalogService.sections_for_run``); only these get slides."""
        if not self.available:
            raise RuntimeError("python-pptx is not installed")
        from pptx.dml.color import RGBColor  # noqa: PLC0415
        from pptx.enum.shapes import MSO_SHAPE  # noqa: PLC0415
        from pptx.enum.text import MSO_ANCHOR, PP_ALIGN  # noqa: PLC0415

        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)

        self._RGBColor = RGBColor
        self._MSO_SHAPE = MSO_SHAPE
        self._MSO_ANCHOR = MSO_ANCHOR
        self._PP_ALIGN = PP_ALIGN
        self._report_title = title
        self._period_label = (f"{summary.filters.start_date or 'all'} to "
                              f"{summary.filters.end_date or 'all'}")

        Inches = self._Inches
        prs = self._Presentation()
        prs.slide_width = Inches(_SLIDE_W_IN)
        prs.slide_height = Inches(_SLIDE_H_IN)
        self._prs = prs
        self._blank = prs.slide_layouts[6]
        self._sec_n = 0

        if summary.summary_type in PRICING_SUMMARY_TYPES:
            self._footer_note = "All figures computed from scraped product/retailer data"
            self._build_pricing_slides(summary, title, charts, sections, insights)
        else:
            self._footer_note = "All figures computed from scraped reviews"
            self._build_review_slides(summary, insights, charts, title, sections)

        prs.save(str(path))
        return str(path)

    def _build_review_slides(self, summary: ReportSummary, insights: list[dict],
                              charts: dict[str, bytes], title: str, sections: list[dict]) -> None:
        by_section: dict[str, list[dict]] = {}
        for i in insights:
            by_section.setdefault(i.get("section"), []).append(i)

        def show(section_id: str) -> bool:
            return included is None or section_id in included

        cov = summary.data_coverage
        ss = summary.sentiment_summary

        self._cover_slide(title, cov, ss)

        slide, y = self._section_slide(
            "Report scope & coverage",
            "Exactly what is covered in the figures that follow, so every "
            "number that follows can be read in context.")
        self._scorecard(slide, y, [
            ("Reviews analysed", str(cov.total_reviews)),
            ("Unique reviews", str(cov.unique_reviews)),
            ("Products", str(cov.total_products)),
            ("Brands", str(cov.brands)),
            ("Platforms", str(cov.platforms)),
        ])
        self._caption(
            slide, y + 1.3,
            f"With rating: {cov.reviews_with_rating}   |   "
            f"With text: {cov.reviews_with_text}   |   "
            f"With date: {cov.reviews_with_date}")

        # ── configured sections (database catalog), in report order ─────
        def charts_on(opts):
            return opts.get("show_charts", True)

        def r_executive(name, intro, opts):
            slide, y = self._section_slide(name, intro)
            self._executive_cards(slide, y, by_section.get(SECTION_EXECUTIVE_SUMMARY, [])[:opts.get("max_points", 6)])

        def r_scorecard(name, intro, opts):
            slide, y = self._section_slide(name, intro)
            self._scorecard(slide, y, [
                ("Net sentiment", str(ss.net_sentiment)),
                ("Positive %", str(ss.positive_pct)),
                ("Negative %", str(ss.negative_pct)),
                ("Avg rating", str(ss.average_rating)),
            ])
            if charts_on(opts):
                self._img(slide, charts, "sentiment_donut", _MARGIN_IN, y + 1.5, 4.4, 3.3)

        def r_brands(name, intro, opts):
            limit = opts.get("max_points", 2)
            if summary.brand_metrics:
                slide, y = self._section_slide(name, intro)
                if charts_on(opts):
                    self._img(slide, charts, "share_of_voice", _MARGIN_IN, y, 5.85, 3.2)
                    self._img(slide, charts, "brand_net_sentiment", _MARGIN_IN + 6.1, y, 6.0, 3.2)
                    y += 3.4
                self._points(slide, y, by_section.get(SECTION_BRAND_COMPARISON, []), limit)
                slide2, y2 = self._section_slide(f"{name} — brand table", None)
                self._brand_table(slide2, y2, summary.brand_metrics[:10])
            else:
                slide, y = self._section_slide(name, intro)
                self._points(slide, y, by_section.get(SECTION_BRAND_COMPARISON, []), limit)

        def chart_then_points(name, intro, opts, chart, w, h, insight_section, default_limit):
            slide, y = self._section_slide(name, intro)
            if charts_on(opts) and self._img(slide, charts, chart, _MARGIN_IN, y, w, h):
                y += h + 0.2
            self._points(slide, y, by_section.get(insight_section, []), opts.get("max_points", default_limit))

        def r_sentiment(name, intro, opts):
            chart_then_points(name, intro, opts, "monthly_trend", 8.6, 3.3, SECTION_SENTIMENT, 3)

        def r_category(name, intro, opts):
            slide, y = self._section_slide(name, intro)
            if charts_on(opts):
                self._img(slide, charts, "theme_bubbles", _MARGIN_IN, y, 5.85, 3.0)
                self._img(slide, charts, "topic_bar", _MARGIN_IN + 6.1, y, 6.0, 3.0)
                y += 3.2
            self._points(slide, y, by_section.get(SECTION_CATEGORY, []), opts.get("max_points", 2))

        def r_topic(name, intro, opts):
            # Topic insights are narrated with the category analysis.
            chart_then_points(name, intro, opts, "topic_bar", 7.2, 3.1, SECTION_CATEGORY, 2)

        def r_complaint(name, intro, opts):
            chart_then_points(name, intro, opts, "complaint_bar", 7.2, 3.1, SECTION_COMPLAINT, 2)

        def r_risk(name, intro, opts):
            chart_then_points(name, intro, opts, "risk_quadrant", 7.2, 3.3, SECTION_RISK, 2)

        def r_engagement(name, intro, opts):
            es = summary.engagement_summary
            slide, y = self._section_slide(name, intro)
            self._scorecard(slide, y, [
                ("Posts", str(es.total_posts)), ("Likes", str(es.total_likes)),
                ("Comments", str(es.total_comments)), ("Shares", str(es.total_shares)),
                ("Avg. engagement/post", str(es.average_engagement_per_post)),
            ])
            self._points(slide, y + 1.5, by_section.get(SECTION_ENGAGEMENT_KPIS, []), opts.get("max_points", 2))

        def r_channels(name, intro, opts):
            slide, y = self._section_slide(name, intro)
            if summary.channel_summary:
                if charts_on(opts):
                    self._img(slide, charts, "channel_mix_bar", _MARGIN_IN, y, 5.85, 3.0)
                    self._img(slide, charts, "engagement_trend", _MARGIN_IN + 6.1, y, 6.0, 3.0)
                    y += 3.2
                self._channel_table(slide, y, summary.channel_summary)
            else:
                self._caption(slide, y, "No social posts matched the report filters.")

        def r_influencers(name, intro, opts):
            inf = summary.influencer_summary
            slide, y = self._section_slide(name, intro)
            self._scorecard(slide, y, [
                ("Influencer posts", str(inf.influencer_posts)),
                ("Influencer share %", str(inf.influencer_share_pct)),
                ("Verified posts", str(inf.verified_posts)),
                ("Verified share %", str(inf.verified_share_pct)),
            ])
            if inf.by_tier:
                self._influencer_tier_table(slide, y + 1.4, inf.by_tier)

        def r_promotion(name, intro, opts):
            slide, y = self._section_slide(name, intro)
            if summary.promotion_summary:
                self._promotion_table(slide, y, summary.promotion_summary)
            else:
                self._caption(slide, y, "No promotional products were observed in the scraped data for this period.")

        def r_aftersales(name, intro, opts):
            slide, y = self._section_slide(name, intro)
            if summary.aftersales_summary:
                self._caption(slide, y, summary.aftersales_summary[0].proxy_note)
                self._aftersales_table(slide, y + 0.4, summary.aftersales_summary)
            else:
                self._caption(slide, y, "No installation/repair/spares/warranty mentions found in the scraped reviews.")

        def r_whitespace(name, intro, opts):
            slide, y = self._section_slide(name, intro)
            if summary.whitespace_summary:
                self._whitespace_table(slide, y, summary.whitespace_summary)
            else:
                note = summary.unsupported_sections.get("competitive_white_space")
                self._caption(slide, y, note or "No competitive gaps met the configured thresholds this period.")

        def r_outlook(name, intro, opts):
            slide, y = self._section_slide(name, intro)
            self._caption(slide, y, summary.outlook_summary.caveat)
            if charts_on(opts):
                self._img(slide, charts, "outlook_projection", _MARGIN_IN, y + 0.4, 6.8, 2.8)
                self._outlook_table(slide, y + 3.3, summary.outlook_summary.points)
            else:
                self._outlook_table(slide, y + 0.5, summary.outlook_summary.points)

        def r_media(name, intro, opts):
            ms = summary.media_summary
            slide, y = self._section_slide(name, intro)
            if ms.total_mentions:
                self._scorecard(slide, y, [
                    ("Mentions", str(ms.total_mentions)), ("Net sentiment", str(ms.net_sentiment)),
                    ("Top keyword", ms.top_keyword or "—"),
                    ("Top keyword mentions", str(ms.top_keyword_mentions)),
                ])
                if charts_on(opts):
                    self._img(slide, charts, "media_source_bar", _MARGIN_IN, y + 1.3, 6.8, 2.3)
                self._media_source_table(slide, y + 3.8, ms.by_source)
            else:
                self._caption(slide, y, "No Google News mentions found for this period.")

        def r_recommendations(name, intro, opts):
            slide, y = self._section_slide(name, intro)
            self._reco_table(slide, y, by_section.get(SECTION_RECOMMENDATIONS, []))

        _render_sections(sections, {
            SECTION_EXECUTIVE_SUMMARY: r_executive,
            SECTION_SCORECARD: r_scorecard,
            SECTION_BRAND_COMPARISON: r_brands,
            SECTION_SENTIMENT: r_sentiment,
            SECTION_CATEGORY: r_category,
            SECTION_TOPIC: r_topic,
            SECTION_COMPLAINT: r_complaint,
            SECTION_RISK: r_risk,
            SECTION_ENGAGEMENT_KPIS: r_engagement,
            SECTION_CHANNEL_MIX: r_channels,
            SECTION_INFLUENCER_VOICE: r_influencers,
            SECTION_PROMOTION: r_promotion,
            SECTION_AFTERSALES: r_aftersales,
            SECTION_WHITESPACE: r_whitespace,
            SECTION_OUTLOOK: r_outlook,
            SECTION_MEDIA_VOICE: r_media,
            SECTION_RECOMMENDATIONS: r_recommendations,
        }, lambda n, i, o, m: self._library_slides(summary, charts, by_section.get(m, []), n, i, o, m))

        slide, y = self._section_slide(
            "Appendix: methodology, definitions & data caveats",
            "How the data was collected and scored, and how far each number can be trusted.")
        self._appendix(slide, y, summary)

    # ── pricing/availability/seller domain ──────────────────────────────────

    def _build_pricing_slides(self, summary: ReportSummary, title: str,
                              charts: dict[str, bytes] | None, sections: list[dict],
                              insights: list[dict] | None = None) -> None:
        charts = charts or {}
        cov = summary.data_coverage
        pricing = summary.pricing_summary
        spreads = [m.price_spread_pct for m in pricing if m.price_spread_pct is not None]
        avg_spread = round(sum(spreads) / len(spreads), 2) if spreads else None

        self._cover_slide_pricing(title, cov, pricing, avg_spread)

        slide, y = self._section_slide(
            "Report scope & coverage", "Exactly what is covered in the figures that follow.")
        self._scorecard(slide, y, [
            ("Products compared", str(len(pricing))),
            ("Listings scanned", str(cov.total_products)),
            ("Platforms", str(cov.platforms)),
            ("Brands", str(cov.brands)),
            ("Categories", str(cov.categories)),
        ])

        def chart_table(name, intro, opts, chart, h, table_fn, rows):
            slide, y = self._section_slide(name, intro)
            has_chart = opts.get("show_charts", True) and self._img(
                slide, charts, chart, _MARGIN_IN, y, 5.85, h)
            table_fn(slide, y, rows, left_in=_MARGIN_IN + 6.1 if has_chart else _MARGIN_IN)

        _render_sections(sections, {
            SECTION_PRICE_COMPARISON: lambda n, i, o: chart_table(
                n, i, o, "price_spread_bar", 3.2, self._pricing_table, pricing[:12]),
            SECTION_AVAILABILITY: lambda n, i, o: chart_table(
                n, i, o, "availability_stack", 3.0, self._availability_table, summary.availability_summary),
            SECTION_SELLER_COMPARISON: lambda n, i, o: chart_table(
                n, i, o, "seller_competitiveness_bar", 3.2, self._seller_table, summary.seller_summary[:12]),
        }, lambda n, i, o, m: self._library_slides(
            summary, charts, [x for x in insights or [] if x.get("section") == m], n, i, o, m))

        slide, y = self._section_slide(
            "Appendix: methodology & data caveats",
            "How the data was collected, and how far each number can be trusted.")
        self._appendix(slide, y, summary)

    # ── module library sections ──────────────────────────────────────────

    def _library_slides(self, summary, charts, points, name, intro, opts, module_id) -> None:
        """A module-library result: KPI tiles, chart + table, then a findings
        slide (insights, example mentions, method notes)."""
        IN = self._Inches
        res = (summary.module_results or {}).get(module_id) or {}
        slide, y = self._section_slide(name, intro)
        if res.get("status") != "ok":
            reason = res.get("reason") or "the analysis was not computed for this summary"
            self._caption(slide, y, f"Not enough data for this analysis: {reason}.")
            return
        kpis = res.get("kpis") or []
        if kpis:
            y = self._scorecard(slide, y, [(k["label"], fmt_value(k.get("value"), k.get("unit", "")))
                                           for k in kpis])
        left = _MARGIN_IN
        if opts.get("show_charts", True) and (res.get("chart") or {}).get("values"):
            n = len(res["chart"]["values"])
            h = min(_SLIDE_H_IN - 0.75 - y, max(2.2, 0.32 * n + 1.0))
            if self._img(slide, charts, f"lib:{module_id}", _MARGIN_IN, y, h * 6.4 / max(2.2, 0.32 * n + 1.0), h):
                left = _MARGIN_IN + 6.1
        table = res.get("table") or {}
        max_rows = max(1, int((_SLIDE_H_IN - 0.75 - y) / 0.36) - 1)
        rows = [[fmt_value(v) for v in row] for row in (table.get("rows") or [])[:max_rows]]
        if rows:
            width = _SLIDE_W_IN - _MARGIN_IN - left
            frame = slide.shapes.add_table(len(rows) + 1, len(table["columns"]), IN(left), IN(y),
                                           IN(width), IN(0.36 * (len(rows) + 1)))
            self._style_table(frame.table, table["columns"], rows)
            for cell in (c for r in frame.table.rows for c in r.cells):
                for para in cell.text_frame.paragraphs:
                    for run in para.runs:
                        run.font.size = self._Pt(8.5)

        slide, y = self._section_slide(f"{name}: key findings", None)
        y = self._points(slide, y, points, opts.get("max_points", 3))
        notes = [f"Example: “{e.get('text')}”" for e in (res.get("evidence") or [])[:2]]
        notes += [f"Method: {n}" for n in res.get("notes") or []]
        notes.append(f"Records analysed: {res.get('records_analysed', 0)}.")
        for line in notes:
            if y > _SLIDE_H_IN - 1.0:
                break
            self._caption(slide, y + 0.1, line)
            y += 0.45

    def _cover_slide_pricing(self, title, cov, pricing, avg_spread) -> None:
        IN, RGB = self._Inches, self._RGBColor
        slide = self._prs.slides.add_slide(self._blank)

        bg = slide.shapes.add_shape(self._MSO_SHAPE.RECTANGLE, IN(0), IN(0), IN(_SLIDE_W_IN), IN(_SLIDE_H_IN))
        bg.fill.solid()
        bg.fill.fore_color.rgb = RGB.from_string(_hx(PALETTE["ink"]))
        bg.line.fill.background()
        bg.shadow.inherit = False

        self._cover_text(
            slide, title, "Pricing & Competitive Intelligence Report",
            f"Generated from {cov.total_products} product listing(s) across "
            f"{cov.platforms} platform(s) and {cov.brands} brand(s). "
            f"Period: {self._period_label}.",
            [("Products compared", str(len(pricing))),
             ("Listings scanned", str(cov.total_products)),
             ("Avg price spread", f"{avg_spread}%" if avg_spread is not None else "—"),
             ("Platforms", str(cov.platforms))],
            "All figures are computed in Python directly from scraped product and "
            "retailer data -- point-in-time, not a historical trend.",
        )
        self._cover_motif(slide)

    def _pricing_table(self, slide, top_in: float, pricing: list, left_in: float = _MARGIN_IN) -> None:
        IN = self._Inches
        head = ["Product", "Brand", "Listings", "Min", "Max", "Spread %", "Cheapest"]
        rows = [[m.product_name or m.group_key, m.brand, m.listing_count, m.min_price,
                 m.max_price, m.price_spread_pct, m.cheapest_platform] for m in pricing]
        rows = rows or [["—", "—", "—", "—", "—", "—", "—"]]
        n = len(rows) + 1
        width = _MARGIN_IN + _CONTENT_W_IN - left_in
        gframe = slide.shapes.add_table(n, len(head), IN(left_in), IN(top_in),
                                        IN(width), IN(0.4 * n))
        self._style_table(gframe.table, head, rows)

    def _availability_table(self, slide, top_in: float, availability: list, left_in: float = _MARGIN_IN) -> None:
        IN = self._Inches
        head = ["Platform", "In stock", "Out of stock", "Partial", "Unknown", "In-stock %"]
        rows = [[m.platform, m.in_stock, m.out_of_stock, m.partially_available,
                 m.unknown, m.in_stock_pct] for m in availability]
        rows = rows or [["—", "—", "—", "—", "—", "—"]]
        n = len(rows) + 1
        width = _MARGIN_IN + _CONTENT_W_IN - left_in
        gframe = slide.shapes.add_table(n, len(head), IN(left_in), IN(top_in),
                                        IN(width), IN(0.4 * n))
        self._style_table(gframe.table, head, rows)

    def _seller_table(self, slide, top_in: float, sellers: list, left_in: float = _MARGIN_IN) -> None:
        IN = self._Inches
        head = ["Seller", "Platform", "Listings", "Avg price", "Vs. group avg %", "Rating"]
        rows = [[m.seller, m.platform, m.listing_count, m.average_price,
                 m.price_competitiveness_pct, m.seller_rating] for m in sellers]
        rows = rows or [["—", "—", "—", "—", "—", "—"]]
        n = len(rows) + 1
        width = _MARGIN_IN + _CONTENT_W_IN - left_in
        gframe = slide.shapes.add_table(n, len(head), IN(left_in), IN(top_in),
                                        IN(width), IN(0.4 * n))
        self._style_table(gframe.table, head, rows)

    # ── slide-level helpers ─────────────────────────────────────────────

    def _cover_slide(self, title, cov, ss) -> None:
        IN, RGB = self._Inches, self._RGBColor
        slide = self._prs.slides.add_slide(self._blank)

        bg = slide.shapes.add_shape(self._MSO_SHAPE.RECTANGLE, IN(0), IN(0), IN(_SLIDE_W_IN), IN(_SLIDE_H_IN))
        bg.fill.solid()
        bg.fill.fore_color.rgb = RGB.from_string(_hx(PALETTE["ink"]))
        bg.line.fill.background()
        bg.shadow.inherit = False

        self._cover_text(
            slide, title, "Retail Review Analytics Report",
            f"Generated from {cov.total_reviews} marketplace reviews across "
            f"{cov.platforms} platform(s) and {cov.brands} brand(s). "
            f"Period: {self._period_label}.",
            [("Reviews analysed", str(cov.total_reviews)),
             ("Net sentiment", str(ss.net_sentiment)),
             ("Avg rating", str(ss.average_rating)),
             ("Platforms", str(cov.platforms))],
            "All figures are computed in Python from scraped reviews; narrative "
            "is validated against those figures.",
        )
        self._cover_motif(slide)

    def _section_slide(self, heading_text: str, intro: str | None):
        IN, Pt, RGB = self._Inches, self._Pt, self._RGBColor
        slide = self._prs.slides.add_slide(self._blank)
        self._sec_n += 1
        x, y = _MARGIN_IN, 0.35

        hues = [PALETTE["purple"], PALETTE["coral"], PALETTE["blue"]]
        for i, hue in enumerate(hues):
            shp = slide.shapes.add_shape(self._MSO_SHAPE.CHEVRON, IN(x + 0.09 * i), IN(y + 0.03), IN(0.2), IN(0.2))
            shp.fill.solid()
            shp.fill.fore_color.rgb = RGB.from_string(_hx(hue))
            shp.line.fill.background()
            shp.shadow.inherit = False

        tb = slide.shapes.add_textbox(IN(x + 0.75), IN(y - 0.1), IN(_CONTENT_W_IN - 0.75), IN(0.95))
        tf = tb.text_frame
        tf.word_wrap = True
        p0 = tf.paragraphs[0]
        r0 = p0.add_run()
        r0.text = f"SECTION {self._sec_n:02d}"
        r0.font.size, r0.font.name = Pt(10), _FONT_BODY
        r0.font.color.rgb = RGB.from_string(_hx(PALETTE["ink_muted"]))
        p1 = tf.add_paragraph()
        r1 = p1.add_run()
        r1.text = heading_text
        r1.font.size, r1.font.bold, r1.font.name = Pt(22), True, _FONT_HEADING
        r1.font.color.rgb = RGB.from_string(_hx(PALETTE["ink"]))

        cursor = y + 0.95
        if intro:
            box = slide.shapes.add_shape(self._MSO_SHAPE.RECTANGLE, IN(x), IN(cursor), IN(_CONTENT_W_IN), IN(0.55))
            box.fill.solid()
            box.fill.fore_color.rgb = RGB.from_string(_hx(PALETTE["surface"]))
            box.line.fill.background()
            box.shadow.inherit = False
            tf2 = box.text_frame
            tf2.word_wrap = True
            tf2.margin_left, tf2.margin_right = IN(0.15), IN(0.15)
            tf2.margin_top, tf2.margin_bottom = IN(0.07), IN(0.07)
            tf2.vertical_anchor = self._MSO_ANCHOR.MIDDLE
            p = tf2.paragraphs[0]
            rb = p.add_run()
            rb.text = "What it tells the client:  "
            rb.font.bold, rb.font.size, rb.font.name = True, Pt(11), _FONT_BODY
            rb.font.color.rgb = RGB.from_string(_hx(PALETTE["ink"]))
            rt = p.add_run()
            rt.text = intro
            rt.font.size, rt.font.name = Pt(11), _FONT_BODY
            rt.font.color.rgb = RGB.from_string(_hx(PALETTE["ink"]))
            cursor += 0.72
        else:
            cursor += 0.12

        self._footer(slide)
        return slide, cursor

    def _footer(self, slide) -> None:
        IN, Pt, RGB = self._Inches, self._Pt, self._RGBColor
        line_y = _SLIDE_H_IN - 0.55

        rule = slide.shapes.add_shape(self._MSO_SHAPE.RECTANGLE, IN(_MARGIN_IN), IN(line_y),
                                      IN(_CONTENT_W_IN), IN(0.012))
        rule.fill.solid()
        rule.fill.fore_color.rgb = RGB.from_string(_hx(PALETTE["border"]))
        rule.line.fill.background()
        rule.shadow.inherit = False

        tb = slide.shapes.add_textbox(IN(_MARGIN_IN), IN(line_y + 0.06), IN(9.5), IN(0.35))
        tf = tb.text_frame
        p = tf.paragraphs[0]
        r = p.add_run()
        r.text = (f"{self._report_title} | {self._period_label} | "
                 f"{getattr(self, '_footer_note', 'All figures computed from scraped reviews')}")
        r.font.size, r.font.name = Pt(8), _FONT_BODY
        r.font.color.rgb = RGB.from_string(_hx(PALETTE["ink_muted"]))

        badge_w, badge_h = 1.1, 0.32
        bx = _SLIDE_W_IN - _MARGIN_IN - badge_w
        badge = slide.shapes.add_shape(self._MSO_SHAPE.ROUNDED_RECTANGLE, IN(bx), IN(line_y + 0.04),
                                       IN(badge_w), IN(badge_h))
        badge.adjustments[0] = 0.5
        badge.fill.solid()
        badge.fill.fore_color.rgb = RGB.from_string(_hx(PALETTE["ink"]))
        badge.line.fill.background()
        badge.shadow.inherit = False
        tf2 = badge.text_frame
        tf2.word_wrap = False
        tf2.vertical_anchor = self._MSO_ANCHOR.MIDDLE
        p2 = tf2.paragraphs[0]
        p2.alignment = self._PP_ALIGN.CENTER
        r2 = p2.add_run()
        r2.text = f"Page {len(self._prs.slides)}"
        r2.font.size, r2.font.bold, r2.font.name = Pt(9), True, _FONT_BODY
        r2.font.color.rgb = RGB.from_string("FFFFFF")

    def _img(self, slide, charts: dict, name: str, left_in: float, top_in: float,
             w_in: float, h_in: float) -> bool:
        data = charts.get(name)
        if not data:
            return False
        IN = self._Inches
        slide.shapes.add_picture(io.BytesIO(data), IN(left_in), IN(top_in), width=IN(w_in), height=IN(h_in))
        return True

    def _scorecard(self, slide, top_in: float, cells: list[tuple[str, str]]) -> float:
        IN, Pt, RGB = self._Inches, self._Pt, self._RGBColor
        n = len(cells)
        gap = 0.15
        w = (_CONTENT_W_IN - gap * (n - 1)) / n
        h = 1.1
        x = _MARGIN_IN
        for label, value in cells:
            box = slide.shapes.add_shape(self._MSO_SHAPE.RECTANGLE, IN(x), IN(top_in), IN(w), IN(h))
            box.fill.solid()
            box.fill.fore_color.rgb = RGB.from_string("FFFFFF")
            box.line.color.rgb = RGB.from_string(_hx(PALETTE["border"]))
            box.line.width = Pt(0.75)
            box.shadow.inherit = False
            tf = box.text_frame
            tf.word_wrap = True
            tf.vertical_anchor = self._MSO_ANCHOR.MIDDLE
            p0 = tf.paragraphs[0]
            p0.alignment = self._PP_ALIGN.CENTER
            r0 = p0.add_run()
            r0.text = label
            r0.font.size, r0.font.name = Pt(9), _FONT_BODY
            r0.font.color.rgb = RGB.from_string(_hx(PALETTE["ink_muted"]))
            p1 = tf.add_paragraph()
            p1.alignment = self._PP_ALIGN.CENTER
            r1 = p1.add_run()
            r1.text = value
            r1.font.size, r1.font.bold, r1.font.name = Pt(22), True, _FONT_HEADING
            r1.font.color.rgb = RGB.from_string(_hx(PALETTE["ink"]))
            x += w + gap
        return top_in + h + 0.2

    def _caption(self, slide, top_in: float, text: str) -> None:
        IN, Pt, RGB = self._Inches, self._Pt, self._RGBColor
        tb = slide.shapes.add_textbox(IN(_MARGIN_IN), IN(top_in), IN(_CONTENT_W_IN), IN(0.3))
        tf = tb.text_frame
        tf.word_wrap = True
        p = tf.paragraphs[0]
        r = p.add_run()
        r.text = text
        r.font.size, r.font.name = Pt(9), _FONT_BODY
        r.font.color.rgb = RGB.from_string(_hx(PALETTE["ink_muted"]))

    def _cover_text(self, slide, title, subtitle, body_line, cells, footnote) -> None:
        """The cover's text block plus the accent-rule/prepared-date
        caption beneath it -- shared by both cover slides so PDF and PPTX
        build the identical cover structure from the same call shape as
        pdf_generator.py's _cover_block: eyebrow, title, subtitle, a plain
        (non-boxed) info line, a metrics line, a small-print caveat, a big
        gap, then the accent rule and caption. No KPI tiles on the cover
        itself, matching the reference report's own cover."""
        IN, Pt, RGB = self._Inches, self._Pt, self._RGBColor
        now = datetime.now(timezone.utc)
        prepared = f"{now.day} {now.strftime('%B %Y')}"
        cells_line = "   |   ".join(f"{k}: {v}" for k, v in cells)

        tb = slide.shapes.add_textbox(IN(1.0), IN(1.4), IN(_COVER_COL_IN), IN(4.5))
        tf = tb.text_frame
        tf.word_wrap = True
        p0 = tf.paragraphs[0]
        r0 = p0.add_run()
        r0.text = "GENERATED REPORT  |  LIVE ANALYTICS"
        r0.font.size, r0.font.name = Pt(12), _FONT_BODY
        r0.font.color.rgb = RGB.from_string("B8BEC9")
        p1 = tf.add_paragraph()
        p1.space_before = Pt(10)
        r1 = p1.add_run()
        r1.text = title
        r1.font.size, r1.font.bold, r1.font.name = Pt(38), True, _FONT_HEADING
        r1.font.color.rgb = RGB.from_string("FFFFFF")
        p2 = tf.add_paragraph()
        p2.space_before = Pt(6)
        r2 = p2.add_run()
        r2.text = subtitle
        r2.font.size, r2.font.name = Pt(18), _FONT_HEADING
        r2.font.color.rgb = RGB.from_string("D7DCE3")
        p3 = tf.add_paragraph()
        p3.space_before = Pt(14)
        r3 = p3.add_run()
        r3.text = body_line
        r3.font.size, r3.font.name = Pt(13.5), _FONT_BODY
        r3.font.color.rgb = RGB.from_string("C9CDD6")
        p4 = tf.add_paragraph()
        p4.space_before = Pt(4)
        r4 = p4.add_run()
        r4.text = cells_line
        r4.font.size, r4.font.name = Pt(13.5), _FONT_BODY
        r4.font.color.rgb = RGB.from_string("C9CDD6")
        p5 = tf.add_paragraph()
        p5.space_before = Pt(4)
        r5 = p5.add_run()
        r5.text = footnote
        r5.font.size, r5.font.name = Pt(10.5), _FONT_BODY
        r5.font.color.rgb = RGB.from_string("9AA1AE")

        rule = slide.shapes.add_shape(self._MSO_SHAPE.RECTANGLE, IN(1.0), IN(6.1), IN(0.55), IN(0.03))
        rule.fill.solid()
        rule.fill.fore_color.rgb = RGB.from_string(_hx(PALETTE["coral"]))
        rule.line.fill.background()
        rule.shadow.inherit = False

        cap = slide.shapes.add_textbox(IN(1.0), IN(6.22), IN(_COVER_COL_IN), IN(0.4))
        tfc = cap.text_frame
        tfc.word_wrap = True
        pc = tfc.paragraphs[0]
        rc = pc.add_run()
        rc.text = f"Prepared {prepared}   |   Confidential — internal analytics"
        rc.font.size, rc.font.name = Pt(10.5), _FONT_BODY
        rc.font.color.rgb = RGB.from_string("9AA1AE")

    def _cover_motif(self, slide) -> None:
        """Double-chevron graphic on the cover -- the exact shape traced
        from the reference report's own cover (see
        ``pdf_generator._COVER_MOTIF_TRIANGLES``), built here as PowerPoint
        freeform shapes from the same traced point lists (converted from
        PDF points to inches) rather than python-pptx's built-in autoshapes,
        so the PDF and PPTX covers show the identical graphic."""
        from app.reporting.generators.pdf_generator import _COVER_MOTIF_TRIANGLES
        RGB = self._RGBColor
        pt_to_in = 1 / 72.0
        emu_per_in = 914400
        for hue_name, points in _COVER_MOTIF_TRIANGLES:
            start = points[0]
            builder = slide.shapes.build_freeform(
                start[0] * pt_to_in, start[1] * pt_to_in, scale=emu_per_in)
            builder.add_line_segments(
                [(x * pt_to_in, y * pt_to_in) for x, y in points[1:]], close=True)
            shp = builder.convert_to_shape()
            shp.fill.solid()
            shp.fill.fore_color.rgb = RGB.from_string(_hx(PALETTE[hue_name]))
            # Same-color hairline stroke (not "no line") -- insurance against
            # a sub-point seam between facets meeting at a shared vertex,
            # without visibly changing the shape.
            shp.line.color.rgb = RGB.from_string(_hx(PALETTE[hue_name]))
            shp.line.width = self._Pt(0.75)
            shp.shadow.inherit = False

    def _points(self, slide, top_in: float, items: list[dict], limit: int = 3) -> float:
        IN, Pt, RGB = self._Inches, self._Pt, self._RGBColor
        items = items[:limit]
        if not items:
            return top_in
        cycle = [PALETTE["coral"], PALETTE["blue"], PALETTE["green"]]
        y = top_in
        for idx, p in enumerate(items):
            hue = cycle[idx % len(cycle)]
            mark = slide.shapes.add_shape(self._MSO_SHAPE.CHEVRON, IN(_MARGIN_IN), IN(y + 0.06), IN(0.15), IN(0.15))
            mark.fill.solid()
            mark.fill.fore_color.rgb = RGB.from_string(_hx(hue))
            mark.line.fill.background()
            mark.shadow.inherit = False

            tb = slide.shapes.add_textbox(IN(_MARGIN_IN + 0.3), IN(y), IN(_CONTENT_W_IN - 0.3), IN(0.78))
            tf = tb.text_frame
            tf.word_wrap = True
            para = tf.paragraphs[0]
            rb = para.add_run()
            rb.text = f"{p.get('title') or ''}: "
            rb.font.bold, rb.font.size, rb.font.name = True, Pt(11), _FONT_BODY
            rb.font.color.rgb = RGB.from_string(_hx(PALETTE["ink"]))
            body = p.get("observation") or ""
            if p.get("business_implication"):
                body = f"{body} {p['business_implication']}"
            rt = para.add_run()
            rt.text = body
            rt.font.size, rt.font.name = Pt(11), _FONT_BODY
            rt.font.color.rgb = RGB.from_string(_hx(PALETTE["ink"]))
            if p.get("validation_status") != "validated":
                rf = para.add_run()
                rf.text = "  [unsupported]"
                rf.font.size, rf.font.italic = Pt(10), True
                rf.font.color.rgb = RGB.from_string(_hx(PALETTE["coral"]))
            y += 0.68
        return y

    def _executive_cards(self, slide, top_in: float, items: list[dict]) -> None:
        if not items:
            return
        IN, Pt, RGB = self._Inches, self._Pt, self._RGBColor
        col_w = (_CONTENT_W_IN - 0.3) / 2
        row_h = 1.55
        for i, p in enumerate(items):
            col, row = i % 2, i // 2
            x = _MARGIN_IN + col * (col_w + 0.3)
            y = top_in + row * (row_h + 0.2)
            box = slide.shapes.add_shape(self._MSO_SHAPE.RECTANGLE, IN(x), IN(y), IN(col_w), IN(row_h))
            box.fill.solid()
            box.fill.fore_color.rgb = RGB.from_string(_hx(PALETTE["surface"]))
            box.line.fill.background()
            box.shadow.inherit = False
            tf = box.text_frame
            tf.word_wrap = True
            tf.margin_left, tf.margin_right = IN(0.15), IN(0.15)
            tf.margin_top, tf.margin_bottom = IN(0.1), IN(0.1)
            p0 = tf.paragraphs[0]
            r0 = p0.add_run()
            r0.text = f"{i + 1}. {p.get('title') or ''}"
            r0.font.bold, r0.font.size, r0.font.name = True, Pt(12), _FONT_HEADING
            r0.font.color.rgb = RGB.from_string(_hx(PALETTE["ink"]))
            p1 = tf.add_paragraph()
            p1.space_before = Pt(4)
            r1 = p1.add_run()
            r1.text = p.get("observation") or ""
            r1.font.size, r1.font.name = Pt(10), _FONT_BODY
            r1.font.color.rgb = RGB.from_string(_hx(PALETTE["ink"]))
            if p.get("business_implication"):
                p2 = tf.add_paragraph()
                p2.space_before = Pt(4)
                r2 = p2.add_run()
                r2.text = "So what: "
                r2.font.bold, r2.font.size, r2.font.name = True, Pt(9.5), _FONT_BODY
                r2.font.color.rgb = RGB.from_string(_hx(PALETTE["ink_muted"]))
                r3 = p2.add_run()
                r3.text = p["business_implication"]
                r3.font.size, r3.font.name = Pt(9.5), _FONT_BODY
                r3.font.color.rgb = RGB.from_string(_hx(PALETTE["ink_muted"]))

    def _style_table(self, table, header: list[str], rows: list[list]) -> None:
        Pt, RGB = self._Pt, self._RGBColor
        for c, text in enumerate(header):
            cell = table.cell(0, c)
            cell.text = str(text)
            cell.fill.solid()
            cell.fill.fore_color.rgb = RGB.from_string(_hx(PALETTE["ink"]))
            run = cell.text_frame.paragraphs[0].runs[0]
            run.font.bold, run.font.size, run.font.name = True, Pt(10), _FONT_BODY
            run.font.color.rgb = RGB.from_string("FFFFFF")
        for r, row in enumerate(rows, start=1):
            for c, val in enumerate(row):
                cell = table.cell(r, c)
                cell.text = "" if val is None else str(val)
                cell.fill.solid()
                cell.fill.fore_color.rgb = RGB.from_string("FFFFFF" if r % 2 else _hx(PALETTE["surface"]))
                if cell.text_frame.paragraphs[0].runs:
                    run = cell.text_frame.paragraphs[0].runs[0]
                    run.font.size, run.font.name = Pt(9.5), _FONT_BODY
                    run.font.color.rgb = RGB.from_string(_hx(PALETTE["ink"]))

    def _brand_table(self, slide, top_in: float, brands: list) -> None:
        IN = self._Inches
        head = ["Brand", "Mentions", "SoV %", "Net sent.", "Pos %", "Neg %", "Rating"]
        rows = [[b.brand, b.mentions, b.share_of_voice_pct, b.net_sentiment,
                b.positive_pct, b.negative_pct, b.average_rating] for b in brands]
        n = len(rows) + 1
        gframe = slide.shapes.add_table(n, len(head), IN(_MARGIN_IN), IN(top_in),
                                        IN(_CONTENT_W_IN), IN(0.4 * n))
        self._style_table(gframe.table, head, rows)

    def _channel_table(self, slide, top_in: float, channels: list) -> None:
        IN = self._Inches
        head = ["Platform", "Posts", "Share %", "Likes", "Comments", "Shares", "Net sent."]
        rows = [[c.platform, c.posts, c.share_of_posts_pct, c.likes, c.comments,
                c.shares, c.net_sentiment] for c in channels]
        n = len(rows) + 1
        gframe = slide.shapes.add_table(n, len(head), IN(_MARGIN_IN), IN(top_in),
                                        IN(_CONTENT_W_IN), IN(0.4 * n))
        self._style_table(gframe.table, head, rows)

    def _influencer_tier_table(self, slide, top_in: float, tiers: list) -> None:
        IN = self._Inches
        head = ["Tier", "Posts", "Total followers", "Net sentiment"]
        rows = [[m.tier, m.posts, m.total_followers, m.net_sentiment] for m in tiers]
        n = len(rows) + 1
        gframe = slide.shapes.add_table(n, len(head), IN(_MARGIN_IN), IN(top_in),
                                        IN(_CONTENT_W_IN), IN(0.4 * n))
        self._style_table(gframe.table, head, rows)

    def _promotion_table(self, slide, top_in: float, promotions: list) -> None:
        IN = self._Inches
        head = ["Promotion type", "Products", "Reviews", "Avg. discount %", "Net sentiment"]
        rows = [[p.promotion_type, p.product_count, p.review_count,
                p.average_discount_pct, p.net_sentiment] for p in promotions]
        n = len(rows) + 1
        gframe = slide.shapes.add_table(n, len(head), IN(_MARGIN_IN), IN(top_in),
                                        IN(_CONTENT_W_IN), IN(0.4 * n))
        self._style_table(gframe.table, head, rows)

    def _aftersales_table(self, slide, top_in: float, rows_in: list) -> None:
        IN = self._Inches
        head = ["Theme", "Mentions", "Negative share %", "Net sentiment"]
        rows = [[m.category, m.mentions, m.negative_share_pct, m.net_sentiment] for m in rows_in]
        n = len(rows) + 1
        gframe = slide.shapes.add_table(n, len(head), IN(_MARGIN_IN), IN(top_in),
                                        IN(_CONTENT_W_IN), IN(0.4 * n))
        self._style_table(gframe.table, head, rows)

    def _whitespace_table(self, slide, top_in: float, gaps: list) -> None:
        IN = self._Inches
        head = ["Theme", "Client net sent.", "Competitor net sent.", "Gap score"]
        rows = [[g.theme, g.client_net_sentiment, g.competitor_net_sentiment, g.gap_score]
                for g in gaps]
        n = len(rows) + 1
        gframe = slide.shapes.add_table(n, len(head), IN(_MARGIN_IN), IN(top_in),
                                        IN(_CONTENT_W_IN), IN(0.4 * n))
        self._style_table(gframe.table, head, rows)

    def _outlook_table(self, slide, top_in: float, points: list) -> None:
        IN = self._Inches
        head = ["Dimension", "Method", "Projected value", "Trailing delta %", "Zone"]
        rows = [[p.dimension, p.method, p.projected_value, p.trailing_delta_pct, p.zone]
                for p in points]
        n = len(rows) + 1
        gframe = slide.shapes.add_table(n, len(head), IN(_MARGIN_IN), IN(top_in),
                                        IN(_CONTENT_W_IN), IN(0.4 * n))
        self._style_table(gframe.table, head, rows)

    def _media_source_table(self, slide, top_in: float, by_source: list) -> None:
        IN = self._Inches
        head = ["Source", "Mentions", "Share %", "Net sentiment"]
        rows = [[s.source_name, s.mentions, s.share_of_mentions_pct, s.net_sentiment]
                for s in by_source]
        n = len(rows) + 1
        gframe = slide.shapes.add_table(n, len(head), IN(_MARGIN_IN), IN(top_in),
                                        IN(_CONTENT_W_IN), IN(0.4 * n))
        self._style_table(gframe.table, head, rows)

    def _reco_table(self, slide, top_in: float, recs: list[dict]) -> None:
        IN = self._Inches
        head = ["Area", "Recommendation", "Pri", "Impact", "Effort"]
        rows = recs[:8]
        data = ([[r.get("area", ""), r.get("recommendation", ""), r.get("priority", ""),
                 r.get("impact", ""), r.get("effort", "")] for r in rows])
        data = list(data) or [["—", "No recommendations generated.", "", "", ""]]
        n = len(data) + 1
        gframe = slide.shapes.add_table(n, len(head), IN(_MARGIN_IN), IN(top_in),
                                        IN(_CONTENT_W_IN), IN(0.5 * n))
        table = gframe.table
        widths = [1.2, 7.03, 0.9, 1.5, 1.5]
        for i, w in enumerate(widths):
            table.columns[i].width = IN(w)
        self._style_table(table, head, data)

    def _appendix(self, slide, top_in: float, summary: ReportSummary) -> None:
        IN, Pt, RGB = self._Inches, self._Pt, self._RGBColor
        tb = slide.shapes.add_textbox(IN(_MARGIN_IN), IN(top_in), IN(_CONTENT_W_IN),
                                      IN(_SLIDE_H_IN - top_in - 0.7))
        tf = tb.text_frame
        tf.word_wrap = True
        state = {"first": True}

        def line(text: str, bold: bool = False) -> None:
            p = tf.paragraphs[0] if state["first"] else tf.add_paragraph()
            state["first"] = False
            r = p.add_run()
            r.text = text
            r.font.size, r.font.bold, r.font.name = Pt(10), bold, _FONT_BODY
            r.font.color.rgb = RGB.from_string(_hx(PALETTE["ink_muted"]))

        for note in summary.data_quality.notes:
            line(f"• {note}")
        if summary.unsupported_sections:
            line("Unsupported sections (no backing data):", bold=True)
            for name, need in summary.unsupported_sections.items():
                line(f"• {name}: requires {need}")
        if summary.summary_type in PRICING_SUMMARY_TYPES:
            line("Note: prices are point-in-time (as of each listing's last scrape), not a "
                "historical trend. Price spread % = (max - min) / min across matched "
                "listings for the same grouped product.")
        else:
            line("KPI definitions: Net sentiment = positive% − negative% over classified "
                "reviews. Share of voice = brand mentions / branded mentions. "
                "Complaints counted on negative/mixed reviews only.")


def _render_sections(sections: list[dict], renderers: dict, library_renderer=None) -> None:
    """Call each configured section's handler block in report order; a
    module-library handler goes to ``library_renderer``; a handler this
    generator has no block for is skipped (logged)."""
    for sec in sections or []:
        fn = renderers.get(sec.get("handler"))
        if fn is None and library_renderer is not None and is_module_handler(sec.get("handler")):
            library_renderer(sec.get("name") or sec.get("section_id"), sec.get("description") or None,
                             sec.get("settings") or {}, module_key(sec))
            continue
        if fn is None:
            _log.warning("event=section_not_rendered section=%s handler=%s",
                         sec.get("section_id"), sec.get("handler"))
            continue
        fn(sec.get("name") or sec.get("section_id"), sec.get("description") or None,
           sec.get("settings") or {})
