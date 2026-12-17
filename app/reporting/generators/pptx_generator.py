"""PPTX report via python-pptx. Imported lazily; ``available`` is False when
python-pptx is not installed (the service still produces PDF/Excel).

Mirrors ``pdf_generator.py``'s content and visual design -- same sections,
same chart PNGs (from ``ChartGenerator.build_all``), same ``PALETTE`` -- but
laid out as presentation slides instead of a flowing document: a dark cover
slide, chevron section marks, a "What it tells the client:" callout under
every heading, up to 3 chevron-bulleted insights per section and numbered
executive-summary cards.
"""

from __future__ import annotations

import io
from pathlib import Path

from app.core.logging import get_logger
from app.reporting.constants import (
    PALETTE,
    PRICING_SUMMARY_TYPES,
    SECTION_AVAILABILITY,
    SECTION_BRAND_COMPARISON,
    SECTION_CATEGORY,
    SECTION_COMPLAINT,
    SECTION_EXECUTIVE_SUMMARY,
    SECTION_INTROS,
    SECTION_PRICE_COMPARISON,
    SECTION_RECOMMENDATIONS,
    SECTION_RISK,
    SECTION_SCORECARD,
    SECTION_SELLER_COMPARISON,
    SECTION_SENTIMENT,
)
from app.reporting.schemas.report_summary import ReportSummary

_log = get_logger("reporting.pptx")

_SLIDE_W_IN = 13.333
_SLIDE_H_IN = 7.5
_MARGIN_IN = 0.6
_CONTENT_W_IN = _SLIDE_W_IN - 2 * _MARGIN_IN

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
                 charts: dict[str, bytes], path: str | Path, title: str) -> str:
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
            self._build_pricing_slides(summary, title)
        else:
            self._footer_note = "All figures computed from scraped reviews"
            self._build_review_slides(summary, insights, charts, title)

        prs.save(str(path))
        return str(path)

    def _build_review_slides(self, summary: ReportSummary, insights: list[dict],
                              charts: dict[str, bytes], title: str) -> None:
        by_section: dict[str, list[dict]] = {}
        for i in insights:
            by_section.setdefault(i.get("section"), []).append(i)

        cov = summary.data_coverage
        ss = summary.sentiment_summary

        self._cover_slide(title, cov, ss)

        slide, y = self._section_slide(
            "Report scope & coverage",
            "Exactly what is covered in the figures that follow, so every "
            "number that follows can be read in context.")
        self._kv_table(slide, y, [
            ["Reviews analysed", str(cov.total_reviews)],
            ["Unique reviews", str(cov.unique_reviews)],
            ["Products", str(cov.total_products)],
            ["Brands", str(cov.brands)],
            ["Platforms", str(cov.platforms)],
            ["With rating / text / date",
             f"{cov.reviews_with_rating} / {cov.reviews_with_text} / {cov.reviews_with_date}"],
        ])

        slide, y = self._section_slide("Executive summary", SECTION_INTROS.get(SECTION_EXECUTIVE_SUMMARY))
        self._executive_cards(slide, y, by_section.get(SECTION_EXECUTIVE_SUMMARY, [])[:6])

        slide, y = self._section_slide("KPI scorecard", SECTION_INTROS.get(SECTION_SCORECARD))
        self._scorecard(slide, y, [
            ("Net sentiment", str(ss.net_sentiment)),
            ("Positive %", str(ss.positive_pct)),
            ("Negative %", str(ss.negative_pct)),
            ("Avg rating", str(ss.average_rating)),
        ])
        self._img(slide, charts, "sentiment_donut", _MARGIN_IN, y + 1.5, 4.4, 3.3)

        if summary.brand_metrics:
            slide, y = self._section_slide("Brand comparison", SECTION_INTROS.get(SECTION_BRAND_COMPARISON))
            self._img(slide, charts, "share_of_voice", _MARGIN_IN, y, 5.85, 3.2)
            self._img(slide, charts, "brand_net_sentiment", _MARGIN_IN + 6.1, y, 6.0, 3.2)
            self._points(slide, y + 3.4, by_section.get(SECTION_BRAND_COMPARISON, []))

            slide2, y2 = self._section_slide("Brand comparison — brand table", None)
            self._brand_table(slide2, y2, summary.brand_metrics[:10])
        else:
            slide, y = self._section_slide("Brand comparison", SECTION_INTROS.get(SECTION_BRAND_COMPARISON))
            self._points(slide, y, by_section.get(SECTION_BRAND_COMPARISON, []))

        slide, y = self._section_slide("Sentiment analysis", SECTION_INTROS.get(SECTION_SENTIMENT))
        self._img(slide, charts, "monthly_trend", _MARGIN_IN, y, 8.6, 3.3)
        self._points(slide, y + 3.5, by_section.get(SECTION_SENTIMENT, []))

        slide, y = self._section_slide("Category & topic insights", SECTION_INTROS.get(SECTION_CATEGORY))
        self._img(slide, charts, "theme_bubbles", _MARGIN_IN, y, 5.85, 3.0)
        self._img(slide, charts, "topic_bar", _MARGIN_IN + 6.1, y, 6.0, 3.0)
        self._points(slide, y + 3.2, by_section.get(SECTION_CATEGORY, []))

        slide, y = self._section_slide("Complaint analysis", SECTION_INTROS.get(SECTION_COMPLAINT))
        self._img(slide, charts, "complaint_bar", _MARGIN_IN, y, 7.2, 3.1)
        self._points(slide, y + 3.3, by_section.get(SECTION_COMPLAINT, []))

        slide, y = self._section_slide("Risk & crisis watch", SECTION_INTROS.get(SECTION_RISK))
        self._img(slide, charts, "risk_quadrant", _MARGIN_IN, y, 7.2, 3.3)
        self._points(slide, y + 3.5, by_section.get(SECTION_RISK, []))

        slide, y = self._section_slide("Recommendations", SECTION_INTROS.get(SECTION_RECOMMENDATIONS))
        self._reco_table(slide, y, by_section.get(SECTION_RECOMMENDATIONS, []))

        slide, y = self._section_slide(
            "Appendix: methodology, definitions & data caveats",
            "How the data was collected and scored, and how far each number can be trusted.")
        self._appendix(slide, y, summary)

    # ── pricing/availability/seller domain ──────────────────────────────────

    def _build_pricing_slides(self, summary: ReportSummary, title: str) -> None:
        cov = summary.data_coverage
        pricing = summary.pricing_summary
        spreads = [m.price_spread_pct for m in pricing if m.price_spread_pct is not None]
        avg_spread = round(sum(spreads) / len(spreads), 2) if spreads else None

        self._cover_slide_pricing(title, cov, pricing, avg_spread)

        slide, y = self._section_slide(
            "Report scope & coverage", "Exactly what is covered in the figures that follow.")
        self._kv_table(slide, y, [
            ["Products compared", str(len(pricing))],
            ["Listings scanned", str(cov.total_products)],
            ["Platforms", str(cov.platforms)],
            ["Brands", str(cov.brands)],
            ["Categories", str(cov.categories)],
        ])

        slide, y = self._section_slide(
            "Price comparison across platforms & sellers", SECTION_INTROS.get(SECTION_PRICE_COMPARISON))
        self._pricing_table(slide, y, pricing[:12])

        slide, y = self._section_slide("Availability by platform", SECTION_INTROS.get(SECTION_AVAILABILITY))
        self._availability_table(slide, y, summary.availability_summary)

        slide, y = self._section_slide("Seller comparison", SECTION_INTROS.get(SECTION_SELLER_COMPARISON))
        self._seller_table(slide, y, summary.seller_summary[:12])

        slide, y = self._section_slide(
            "Appendix: methodology & data caveats",
            "How the data was collected, and how far each number can be trusted.")
        self._appendix(slide, y, summary)

    def _cover_slide_pricing(self, title, cov, pricing, avg_spread) -> None:
        IN, Pt, RGB = self._Inches, self._Pt, self._RGBColor
        slide = self._prs.slides.add_slide(self._blank)

        bg = slide.shapes.add_shape(self._MSO_SHAPE.RECTANGLE, IN(0), IN(0), IN(_SLIDE_W_IN), IN(_SLIDE_H_IN))
        bg.fill.solid()
        bg.fill.fore_color.rgb = RGB.from_string(_hx(PALETTE["ink"]))
        bg.line.fill.background()
        bg.shadow.inherit = False

        tb = slide.shapes.add_textbox(IN(0.8), IN(1.5), IN(_SLIDE_W_IN - 1.6), IN(4.0))
        tf = tb.text_frame
        tf.word_wrap = True
        p0 = tf.paragraphs[0]
        r0 = p0.add_run()
        r0.text = "SAMPLE REPORT  |  GENERATED ANALYTICS"
        r0.font.size, r0.font.name = Pt(11), _FONT_BODY
        r0.font.color.rgb = RGB.from_string("B8BEC9")
        p1 = tf.add_paragraph()
        p1.space_before = Pt(10)
        r1 = p1.add_run()
        r1.text = title
        r1.font.size, r1.font.bold, r1.font.name = Pt(34), True, _FONT_HEADING
        r1.font.color.rgb = RGB.from_string("FFFFFF")
        p2 = tf.add_paragraph()
        p2.space_before = Pt(6)
        r2 = p2.add_run()
        r2.text = "Pricing & Competitive Intelligence Report"
        r2.font.size, r2.font.name = Pt(16), _FONT_HEADING
        r2.font.color.rgb = RGB.from_string("D7DCE3")
        p3 = tf.add_paragraph()
        p3.space_before = Pt(14)
        r3 = p3.add_run()
        r3.text = (f"Generated from {cov.total_products} product listing(s) across "
                  f"{cov.platforms} platform(s) and {cov.brands} brand(s). "
                  f"Period: {self._period_label}.")
        r3.font.size, r3.font.name = Pt(12), _FONT_BODY
        r3.font.color.rgb = RGB.from_string("C9CDD6")

        self._scorecard_dark(slide, 4.2, [
            ("Products compared", str(len(pricing))),
            ("Listings scanned", str(cov.total_products)),
            ("Avg price spread", f"{avg_spread}%" if avg_spread is not None else "—"),
            ("Platforms", str(cov.platforms)),
        ])

        foot = slide.shapes.add_textbox(IN(0.8), IN(6.5), IN(_SLIDE_W_IN - 1.6), IN(0.7))
        tf2 = foot.text_frame
        tf2.word_wrap = True
        p = tf2.paragraphs[0]
        r = p.add_run()
        r.text = ("All figures are computed in Python directly from scraped product and "
                 "retailer data -- point-in-time, not a historical trend.")
        r.font.size, r.font.name = Pt(10), _FONT_BODY
        r.font.color.rgb = RGB.from_string("C9CDD6")

    def _pricing_table(self, slide, top_in: float, pricing: list) -> None:
        IN = self._Inches
        head = ["Product", "Brand", "Listings", "Min", "Max", "Spread %", "Cheapest"]
        rows = [[m.product_name or m.group_key, m.brand, m.listing_count, m.min_price,
                 m.max_price, m.price_spread_pct, m.cheapest_platform] for m in pricing]
        rows = rows or [["—", "—", "—", "—", "—", "—", "—"]]
        n = len(rows) + 1
        gframe = slide.shapes.add_table(n, len(head), IN(_MARGIN_IN), IN(top_in),
                                        IN(_CONTENT_W_IN), IN(0.4 * n))
        self._style_table(gframe.table, head, rows)

    def _availability_table(self, slide, top_in: float, availability: list) -> None:
        IN = self._Inches
        head = ["Platform", "In stock", "Out of stock", "Partial", "Unknown", "In-stock %"]
        rows = [[m.platform, m.in_stock, m.out_of_stock, m.partially_available,
                 m.unknown, m.in_stock_pct] for m in availability]
        rows = rows or [["—", "—", "—", "—", "—", "—"]]
        n = len(rows) + 1
        gframe = slide.shapes.add_table(n, len(head), IN(_MARGIN_IN), IN(top_in),
                                        IN(_CONTENT_W_IN), IN(0.4 * n))
        self._style_table(gframe.table, head, rows)

    def _seller_table(self, slide, top_in: float, sellers: list) -> None:
        IN = self._Inches
        head = ["Seller", "Platform", "Listings", "Avg price", "Vs. group avg %", "Rating"]
        rows = [[m.seller, m.platform, m.listing_count, m.average_price,
                 m.price_competitiveness_pct, m.seller_rating] for m in sellers]
        rows = rows or [["—", "—", "—", "—", "—", "—"]]
        n = len(rows) + 1
        gframe = slide.shapes.add_table(n, len(head), IN(_MARGIN_IN), IN(top_in),
                                        IN(_CONTENT_W_IN), IN(0.4 * n))
        self._style_table(gframe.table, head, rows)

    # ── slide-level helpers ─────────────────────────────────────────────

    def _cover_slide(self, title, cov, ss) -> None:
        IN, Pt, RGB = self._Inches, self._Pt, self._RGBColor
        slide = self._prs.slides.add_slide(self._blank)

        bg = slide.shapes.add_shape(self._MSO_SHAPE.RECTANGLE, IN(0), IN(0), IN(_SLIDE_W_IN), IN(_SLIDE_H_IN))
        bg.fill.solid()
        bg.fill.fore_color.rgb = RGB.from_string(_hx(PALETTE["ink"]))
        bg.line.fill.background()
        bg.shadow.inherit = False

        tb = slide.shapes.add_textbox(IN(0.8), IN(1.5), IN(_SLIDE_W_IN - 1.6), IN(4.0))
        tf = tb.text_frame
        tf.word_wrap = True
        p0 = tf.paragraphs[0]
        r0 = p0.add_run()
        r0.text = "SAMPLE REPORT  |  GENERATED ANALYTICS"
        r0.font.size, r0.font.name = Pt(11), _FONT_BODY
        r0.font.color.rgb = RGB.from_string("B8BEC9")
        p1 = tf.add_paragraph()
        p1.space_before = Pt(10)
        r1 = p1.add_run()
        r1.text = title
        r1.font.size, r1.font.bold, r1.font.name = Pt(34), True, _FONT_HEADING
        r1.font.color.rgb = RGB.from_string("FFFFFF")
        p2 = tf.add_paragraph()
        p2.space_before = Pt(6)
        r2 = p2.add_run()
        r2.text = "Retail Review Analytics Report"
        r2.font.size, r2.font.name = Pt(16), _FONT_HEADING
        r2.font.color.rgb = RGB.from_string("D7DCE3")
        p3 = tf.add_paragraph()
        p3.space_before = Pt(14)
        r3 = p3.add_run()
        r3.text = (f"Generated from {cov.total_reviews} marketplace reviews across "
                  f"{cov.platforms} platform(s) and {cov.brands} brand(s). "
                  f"Period: {self._period_label}.")
        r3.font.size, r3.font.name = Pt(12), _FONT_BODY
        r3.font.color.rgb = RGB.from_string("C9CDD6")

        self._scorecard_dark(slide, 4.2, [
            ("Reviews analysed", str(cov.total_reviews)),
            ("Net sentiment", str(ss.net_sentiment)),
            ("Avg rating", str(ss.average_rating)),
            ("Platforms", str(cov.platforms)),
        ])

        foot = slide.shapes.add_textbox(IN(0.8), IN(6.5), IN(_SLIDE_W_IN - 1.6), IN(0.7))
        tf2 = foot.text_frame
        tf2.word_wrap = True
        p = tf2.paragraphs[0]
        r = p.add_run()
        r.text = ("All figures are computed in Python from scraped reviews; narrative "
                 "is validated against those figures.")
        r.font.size, r.font.name = Pt(10), _FONT_BODY
        r.font.color.rgb = RGB.from_string("C9CDD6")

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

    def _scorecard_dark(self, slide, top_in: float, cells: list[tuple[str, str]]) -> None:
        IN, Pt, RGB = self._Inches, self._Pt, self._RGBColor
        n = len(cells)
        gap = 0.2
        total_w = _SLIDE_W_IN - 1.6
        w = (total_w - gap * (n - 1)) / n
        h = 1.1
        x = 0.8
        for label, value in cells:
            box = slide.shapes.add_shape(self._MSO_SHAPE.RECTANGLE, IN(x), IN(top_in), IN(w), IN(h))
            box.fill.background()
            box.line.color.rgb = RGB.from_string("4A5160")
            box.line.width = Pt(0.75)
            box.shadow.inherit = False
            tf = box.text_frame
            tf.word_wrap = True
            tf.margin_left, tf.margin_top = IN(0.14), IN(0.1)
            p0 = tf.paragraphs[0]
            r0 = p0.add_run()
            r0.text = label
            r0.font.size, r0.font.name = Pt(9), _FONT_BODY
            r0.font.color.rgb = RGB.from_string("B8BEC9")
            p1 = tf.add_paragraph()
            r1 = p1.add_run()
            r1.text = value
            r1.font.size, r1.font.bold, r1.font.name = Pt(22), True, _FONT_HEADING
            r1.font.color.rgb = RGB.from_string("FFFFFF")
            x += w + gap

    def _points(self, slide, top_in: float, items: list[dict]) -> float:
        IN, Pt, RGB = self._Inches, self._Pt, self._RGBColor
        items = items[:3]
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

    def _kv_table(self, slide, top_in: float, rows: list[list[str]]) -> None:
        IN = self._Inches
        n = len(rows) + 1
        gframe = slide.shapes.add_table(n, 2, IN(_MARGIN_IN), IN(top_in), IN(6.0), IN(0.42 * n))
        table = gframe.table
        table.columns[0].width, table.columns[1].width = IN(2.6), IN(3.4)
        self._style_table(table, ["Metric", "Value"], rows)

    def _brand_table(self, slide, top_in: float, brands: list) -> None:
        IN = self._Inches
        head = ["Brand", "Mentions", "SoV %", "Net sent.", "Pos %", "Neg %", "Rating"]
        rows = [[b.brand, b.mentions, b.share_of_voice_pct, b.net_sentiment,
                b.positive_pct, b.negative_pct, b.average_rating] for b in brands]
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
