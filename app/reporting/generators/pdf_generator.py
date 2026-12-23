"""PDF report via ReportLab Platypus, built as a landscape slide deck (not a
flowing portrait document) to match the reference social-listening report: a
dark cover page with a full-bleed double-chevron graphic, one section per
page, colored chevron section marks, a light-gray "What it tells the
client:" callout under every section header, chevron-bulleted insights,
Poppins/Carlito typography and a composed footer. ``PALETTE`` in
constants.py is the single source of truth for every color used here. Page
geometry (13.333in x 7.5in) matches ``pptx_generator.py``'s slide size, so
the PDF and PPTX outputs are visually the same deck in two file formats.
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

_log = get_logger("reporting.pdf")
_FONT_DIR = Path(__file__).resolve().parent.parent / "assets" / "fonts"

# Cover double-chevron graphic, traced from the reference report's own cover
# (pixel-sampled per color region, not hand-built from a formula) so it is a
# faithful match rather than an approximation. Coordinates are in PDF points
# on a 960x540 (13.333x7.5in) page -- the exact page size _cover_motif draws
# on -- each tuple is (palette_hue_name, [(x, y), ...]) for one filled
# polygon; several polygons share a hue, matching the reference's own
# two-chevron, six-facet construction.
_COVER_MOTIF_TRIANGLES: list[tuple[str, list[tuple[float, float]]]] = [
    ('purple', [(540.2, 425.5), (658.69, 277.29), (640.75, 425.5)]),
    ('purple', [(795.77, 277.39), (682.9, 134.2), (679.1, 128.7), (778.35, 128.4)]),
    ('coral', [(658.69, 277.29), (541.5, 127.4), (641.4, 127.75)]),
    ('coral', [(658.69, 277.29), (700.05, 349.95), (640.75, 425.5)]),
    ('orange', [(700.05, 349.95), (658.69, 277.29), (758.05, 277.8)]),
    ('orange', [(658.69, 277.29), (641.4, 127.75), (698.8, 201.9)]),
    ('yellow', [(836.35, 349.95), (795.77, 277.39), (894.7, 277.45)]),
    ('yellow', [(658.69, 277.29), (698.8, 201.9), (758.05, 277.8)]),
    ('green', [(777.4, 425.5), (795.77, 277.39), (836.35, 349.95)]),
    ('green', [(795.77, 277.39), (835.4, 201.55), (894.7, 277.45)]),
    ('blue', [(676.6, 425.5), (779.3, 295.4), (795.77, 277.39), (777.4, 425.5)]),
    ('blue', [(795.77, 277.39), (778.35, 128.4), (835.4, 201.55)]),
]


class PdfReportGenerator:
    def __init__(self) -> None:
        try:
            self._load()
            self.available = True
        except Exception as exc:  # pragma: no cover
            _log.warning("event=reportlab_unavailable error=%s", exc)
            self.available = False

    def _load(self) -> None:
        from reportlab.lib import colors  # noqa: PLC0415
        from reportlab.lib.enums import TA_LEFT  # noqa: PLC0415
        from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet  # noqa: PLC0415
        from reportlab.lib.units import inch, mm  # noqa: PLC0415
        self._colors = colors
        self._inch = inch
        self._mm = mm

        # Landscape slide geometry -- matches pptx_generator.py's 13.333x7.5in
        # widescreen slide exactly, so PDF and PPTX are the same deck.
        self._pagesize = (13.333 * inch, 7.5 * inch)
        self._margin_in = 0.55
        self._content_w_in = 13.333 - 2 * self._margin_in
        self._cover_col_in = 6.3

        self._fonts = {
            "heading": "Helvetica", "heading_bold": "Helvetica-Bold",
            "body": "Helvetica", "body_bold": "Helvetica-Bold",
        }
        try:
            from reportlab.pdfbase import pdfmetrics  # noqa: PLC0415
            from reportlab.pdfbase.pdfmetrics import registerFontFamily  # noqa: PLC0415
            from reportlab.pdfbase.ttfonts import TTFont  # noqa: PLC0415
            files = {
                "Poppins-SemiBold": "Poppins-SemiBold.ttf",
                "Poppins-Bold": "Poppins-Bold.ttf",
                "Carlito": "Carlito-Regular.ttf",
                "Carlito-Bold": "Carlito-Bold.ttf",
            }
            for name, fname in files.items():
                path = _FONT_DIR / fname
                if not path.exists():
                    raise FileNotFoundError(path)
                pdfmetrics.registerFont(TTFont(name, str(path)))
            registerFontFamily("Carlito", normal="Carlito", bold="Carlito-Bold",
                              italic="Carlito", boldItalic="Carlito-Bold")
            registerFontFamily("Poppins-SemiBold", normal="Poppins-SemiBold", bold="Poppins-Bold",
                              italic="Poppins-SemiBold", boldItalic="Poppins-Bold")
            self._fonts = {
                "heading": "Poppins-SemiBold", "heading_bold": "Poppins-Bold",
                "body": "Carlito", "body_bold": "Carlito-Bold",
            }
        except Exception as exc:  # pragma: no cover
            _log.warning("event=custom_fonts_unavailable error=%s", exc)

        F = self._fonts
        base = getSampleStyleSheet()
        ink = colors.HexColor(PALETTE["ink"])
        ink_muted = colors.HexColor(PALETTE["ink_muted"])
        white = colors.white
        self._styles = {
            "cover_eyebrow": ParagraphStyle("ce", parent=base["BodyText"], fontName=F["body"],
                                           fontSize=10, textColor=colors.HexColor("#B8BEC9"),
                                           alignment=TA_LEFT, spaceAfter=10),
            "cover_title": ParagraphStyle("ct", parent=base["Title"], fontName=F["heading_bold"],
                                         fontSize=34, leading=40, textColor=white,
                                         alignment=TA_LEFT, spaceAfter=4),
            "cover_subtitle": ParagraphStyle("cs", parent=base["BodyText"], fontName=F["heading"],
                                            fontSize=16, leading=21, textColor=colors.HexColor("#D7DCE3"),
                                            spaceAfter=10),
            "cover_body": ParagraphStyle("cb", parent=base["BodyText"], fontName=F["body"],
                                        fontSize=11.5, leading=16.5, textColor=colors.HexColor("#C9CDD6")),
            "cover_caption": ParagraphStyle("cc", parent=base["BodyText"], fontName=F["body"],
                                           fontSize=9.5, leading=13, textColor=colors.HexColor("#9AA1AE")),
            "label": ParagraphStyle("lb", parent=base["BodyText"], fontName=F["body"], fontSize=16,
                                    leading=16, textColor=ink),
            "h3": ParagraphStyle("h3", parent=base["Heading3"], fontName=F["heading"],
                                 textColor=ink_muted, fontSize=11, keepWithNext=1),
            "body": ParagraphStyle("b", parent=base["BodyText"], fontName=F["body"],
                                   fontSize=9, leading=13, textColor=ink),
            "bullet": ParagraphStyle("bu", parent=base["BodyText"], fontName=F["body"],
                                     fontSize=9, leading=13.5, textColor=ink),
            "card": ParagraphStyle("cd", parent=base["BodyText"], fontName=F["body"],
                                   fontSize=8.5, leading=13, textColor=ink),
            "kpi": ParagraphStyle("kp", parent=base["BodyText"], fontName=F["body"],
                                  fontSize=9, leading=23, textColor=ink, alignment=TA_LEFT),
            "small": ParagraphStyle("s", parent=base["BodyText"], fontName=F["body"], fontSize=7.5,
                                    textColor=ink_muted),
            "table_cell": ParagraphStyle("tc", parent=base["BodyText"], fontName=F["body"],
                                        fontSize=8, leading=10, textColor=ink),
            "intro": ParagraphStyle("in", parent=base["BodyText"], fontName=F["body"],
                                    fontSize=8.5, leading=12, textColor=ink),
        }

    # ── public ───────────────────────────────────────────────────────────

    def generate(self, summary: ReportSummary, insights: list[dict],
                 charts: dict[str, bytes], path: str | Path, title: str,
                 sections: list[dict]) -> str:
        """``sections``: the report's configured sections in order, each
        ``{section_id, name, description, handler, settings}`` (from
        ``SectionCatalogService.sections_for_run``). Only these are rendered."""
        if not self.available:
            raise RuntimeError("ReportLab is not installed")
        if summary.summary_type in PRICING_SUMMARY_TYPES:
            return self._generate_pricing(summary, path, title, charts, sections, insights)
        return self._generate_review(summary, insights, charts, path, title, sections)

    def _generate_review(self, summary: ReportSummary, insights: list[dict],
                          charts: dict[str, bytes], path: str | Path, title: str,
                          sections: list[dict]) -> str:
        from reportlab.platypus import (  # noqa: PLC0415
            Image, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle,
        )

        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        by_section: dict[str, list[dict]] = {}
        for i in insights:
            by_section.setdefault(i.get("section"), []).append(i)

        self._report_title = title
        self._period_label = (f"{summary.filters.start_date or 'all'} to "
                              f"{summary.filters.end_date or 'all'}")
        self._footer_note = "All figures computed from scraped reviews"

        S = self._styles
        F = self._fonts
        inch = self._inch
        cw = self._content_w_in
        story: list = []
        sec = _Counter()

        def img(name, w=4.6, h=3.0):
            data = charts.get(name)
            if data:
                story.append(Image(io.BytesIO(data), width=w * inch, height=h * inch))
                story.append(Spacer(1, 6))

        def img_row(specs):
            cells, widths, found = [], [], False
            for name, w, h in specs:
                data = charts.get(name)
                widths.append(w * inch)
                if data:
                    cells.append(Image(io.BytesIO(data), width=w * inch, height=h * inch))
                    found = True
                else:
                    cells.append("")
            if found:
                t = Table([cells], colWidths=widths)
                t.setStyle(TableStyle([
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 12),
                    ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
                ]))
                story.append(t)
                story.append(Spacer(1, 6))

        def para(text, style="body"):
            story.append(Paragraph(text, S[style]))

        def heading(text, intro=None):
            n = sec.next()
            if n > 1:
                story.append(PageBreak())
            mark = self._chevron_mark()
            label = Paragraph(
                f'<font color="{PALETTE["ink_muted"]}" size=8>SECTION {n:02d}</font><br/>'
                f'<font name="{F["heading_bold"]}" color="{PALETTE["ink"]}" size=14>{_esc(text)}</font>',
                S["label"],
            )
            tbl = Table([[mark, label]], colWidths=[0.35 * inch, (cw - 0.35) * inch])
            tbl.setStyle(TableStyle([
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
            ]))
            story.append(Spacer(1, 10))
            story.append(tbl)
            story.append(Spacer(1, 5))
            if intro:
                story.append(self._section_intro(intro))
            story.append(Spacer(1, 8))

        def points(section, limit=3):
            items = by_section.get(section, [])[:limit]
            if not items:
                return
            cycle = [PALETTE["coral"], PALETTE["blue"], PALETTE["green"]]
            rows = []
            for idx, p in enumerate(items):
                flag = ("" if p.get("validation_status") == "validated"
                       else f' <font color="{PALETTE["coral"]}">[unsupported]</font>')
                text = f"<b>{_esc(p.get('title'))}:</b> {_esc(p.get('observation'))}"
                if p.get("business_implication"):
                    text += f" {_esc(p['business_implication'])}"
                text += flag
                rows.append([self._bullet_mark(cycle[idx % len(cycle)]), Paragraph(text, S["bullet"])])
            t = Table(rows, colWidths=[0.25 * inch, (cw - 0.25) * inch])
            t.setStyle(TableStyle([
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ]))
            story.append(t)
            story.append(Spacer(1, 8))

        def executive_cards(section, limit=6):
            items = by_section.get(section, [])[:limit]
            if not items:
                return
            col_w = cw / 2 - 0.15
            cards = []
            for i, p in enumerate(items, start=1):
                txt = (f'<font name="{F["heading_bold"]}" size=10 color="{PALETTE["ink"]}">'
                      f'{i}. {_esc(p.get("title"))}</font><br/><br/>{_esc(p.get("observation"))}')
                if p.get("business_implication"):
                    txt += (f'<br/><br/><font color="{PALETTE["ink_muted"]}">'
                           f'<b>So what:</b> {_esc(p["business_implication"])}</font>')
                inner = Table([[Paragraph(txt, S["card"])]], colWidths=[(col_w - 0.3) * inch])
                inner.setStyle(TableStyle([
                    ("BACKGROUND", (0, 0), (-1, -1), self._colors.HexColor(PALETTE["surface"])),
                    ("TOPPADDING", (0, 0), (-1, -1), 10), ("BOTTOMPADDING", (0, 0), (-1, -1), 10),
                    ("LEFTPADDING", (0, 0), (-1, -1), 10), ("RIGHTPADDING", (0, 0), (-1, -1), 10),
                ]))
                cards.append(inner)
            rows = [cards[i:i + 2] for i in range(0, len(cards), 2)]
            if rows and len(rows[-1]) == 1:
                rows[-1].append("")
            grid = Table(rows, colWidths=[col_w * inch, col_w * inch])
            grid.setStyle(TableStyle([
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 8),
            ]))
            story.append(grid)
            story.append(Spacer(1, 8))

        # ── cover page ──────────────────────────────────────────────────
        cov = summary.data_coverage
        cov_ss = summary.sentiment_summary
        story.append(Spacer(1, 55))
        story.append(self._cover_block(
            title, "Retail Review Analytics Report",
            f"Generated from {cov.total_reviews} marketplace reviews across "
            f"{cov.platforms} platform(s) and {cov.brands} brand(s). "
            f"Period: {self._period_label}.",
            [("Reviews analysed", str(cov.total_reviews)),
             ("Net sentiment", str(cov_ss.net_sentiment)),
             ("Avg rating", str(cov_ss.average_rating)),
             ("Platforms", str(cov.platforms))],
            "All figures are computed in Python from scraped reviews; narrative is "
            "validated against those figures.",
        ))
        story.append(PageBreak())

        # ── body ────────────────────────────────────────────────────────
        heading("Report scope & coverage",
               "Exactly what is covered in the figures that follow, so every number "
               "that follows can be read in context.")
        story.append(self._scorecard([
            ("Reviews analysed", str(cov.total_reviews)),
            ("Unique reviews", str(cov.unique_reviews)),
            ("Products", str(cov.total_products)),
            ("Brands", str(cov.brands)),
            ("Platforms", str(cov.platforms)),
        ], col_width=cw / 5 - 0.12))
        story.append(Spacer(1, 10))
        para(
            f"With rating: {cov.reviews_with_rating} &nbsp;|&nbsp; "
            f"With text: {cov.reviews_with_text} &nbsp;|&nbsp; "
            f"With date: {cov.reviews_with_date}", "small")
        story.append(Spacer(1, 8))

        # ── configured sections (database catalog), in report order ─────
        # Each section names a handler; the handler's block below is the
        # existing analysis rendering. Heading + intro come from the section
        # record, so a renamed/re-described section shows that way.
        def r_executive(name, intro, opts):
            heading(name, intro)
            executive_cards(SECTION_EXECUTIVE_SUMMARY, opts.get("max_points", 6))

        def r_scorecard(name, intro, opts):
            heading(name, intro)
            ss = summary.sentiment_summary
            story.append(self._scorecard([
                ("Net sentiment", str(ss.net_sentiment)),
                ("Positive %", str(ss.positive_pct)),
                ("Negative %", str(ss.negative_pct)),
                ("Avg rating", str(ss.average_rating)),
            ]))
            if opts.get("show_charts", True):
                img("sentiment_donut", 4.2, 3.0)

        def r_brands(name, intro, opts):
            heading(name, intro)
            if summary.brand_metrics:
                if opts.get("show_charts", True):
                    img_row([("share_of_voice", 4.4, 2.7), ("brand_net_sentiment", 6.0, 2.7)])
                story.append(self._brand_table(summary))
            points(SECTION_BRAND_COMPARISON, limit=opts.get("max_points", 2))

        def r_sentiment(name, intro, opts):
            heading(name, intro)
            if opts.get("show_charts", True):
                img("monthly_trend", 8.5, 3.2)
            points(SECTION_SENTIMENT, limit=opts.get("max_points", 3))

        def r_category(name, intro, opts):
            heading(name, intro)
            if opts.get("show_charts", True):
                img_row([("theme_bubbles", 5.0, 2.8), ("topic_bar", 5.8, 2.8)])
            points(SECTION_CATEGORY, limit=opts.get("max_points", 2))

        def r_topic(name, intro, opts):
            # Topic insights are narrated with the category analysis.
            heading(name, intro)
            if opts.get("show_charts", True):
                img("topic_bar", 7.5, 3.0)
            points(SECTION_CATEGORY, limit=opts.get("max_points", 2))

        def r_complaint(name, intro, opts):
            heading(name, intro)
            if opts.get("show_charts", True):
                img("complaint_bar", 7.5, 3.0)
            points(SECTION_COMPLAINT, limit=opts.get("max_points", 2))

        def r_risk(name, intro, opts):
            heading(name, intro)
            if opts.get("show_charts", True):
                img("risk_quadrant", 6.8, 3.3)
            points(SECTION_RISK, limit=opts.get("max_points", 2))

        def r_engagement(name, intro, opts):
            heading(name, intro)
            es = summary.engagement_summary
            story.append(self._scorecard([
                ("Posts", str(es.total_posts)),
                ("Likes", str(es.total_likes)),
                ("Comments", str(es.total_comments)),
                ("Shares", str(es.total_shares)),
                ("Avg. engagement/post", str(es.average_engagement_per_post)),
            ], col_width=cw / 5 - 0.12))
            points(SECTION_ENGAGEMENT_KPIS, limit=opts.get("max_points", 2))

        def r_channels(name, intro, opts):
            heading(name, intro)
            if summary.channel_summary:
                if opts.get("show_charts", True):
                    img_row([("channel_mix_bar", 4.4, 2.7), ("engagement_trend", 4.4, 2.7)])
                story.append(self._channel_table(summary))
            else:
                para("No social posts matched the report filters.", "small")
            points(SECTION_CHANNEL_MIX, limit=opts.get("max_points", 2))

        def r_influencers(name, intro, opts):
            heading(name, intro)
            inf = summary.influencer_summary
            story.append(self._scorecard([
                ("Influencer posts", str(inf.influencer_posts)),
                ("Influencer share %", str(inf.influencer_share_pct)),
                ("Verified posts", str(inf.verified_posts)),
                ("Verified share %", str(inf.verified_share_pct)),
            ], col_width=cw / 4 - 0.12))
            if inf.by_tier:
                story.append(Spacer(1, 8))
                story.append(self._influencer_tier_table(summary))
            points(SECTION_INFLUENCER_VOICE, limit=opts.get("max_points", 2))

        def r_promotion(name, intro, opts):
            heading(name, intro)
            if summary.promotion_summary:
                story.append(self._promotion_table(summary))
            else:
                para("No promotional products were observed in the scraped data for this period.", "small")
            points(SECTION_PROMOTION, limit=opts.get("max_points", 2))

        def r_aftersales(name, intro, opts):
            heading(name, intro)
            if summary.aftersales_summary:
                para(f"<i>{_esc(summary.aftersales_summary[0].proxy_note)}</i>", "small")
                story.append(Spacer(1, 6))
                story.append(self._aftersales_table(summary))
            else:
                para("No installation/repair/spares/warranty mentions found in the scraped reviews.", "small")
            points(SECTION_AFTERSALES, limit=opts.get("max_points", 2))

        def r_whitespace(name, intro, opts):
            heading(name, intro)
            if summary.whitespace_summary:
                story.append(self._whitespace_table(summary))
            else:
                note = summary.unsupported_sections.get("competitive_white_space")
                para(note or "No competitive gaps met the configured thresholds this period.", "small")
            points(SECTION_WHITESPACE, limit=opts.get("max_points", 2))

        def r_outlook(name, intro, opts):
            heading(name, intro)
            para(f"<i>{_esc(summary.outlook_summary.caveat)}</i>", "small")
            story.append(Spacer(1, 6))
            if opts.get("show_charts", True):
                img("outlook_projection", 6.8, 3.0)
            story.append(self._outlook_table(summary))
            points(SECTION_OUTLOOK, limit=opts.get("max_points", 2))

        def r_media(name, intro, opts):
            heading(name, intro)
            ms = summary.media_summary
            if ms.total_mentions:
                story.append(self._scorecard([
                    ("Mentions", str(ms.total_mentions)),
                    ("Net sentiment", str(ms.net_sentiment)),
                    ("Top keyword", ms.top_keyword or "—"),
                    ("Top keyword mentions", str(ms.top_keyword_mentions)),
                ], col_width=cw / 4 - 0.12))
                if opts.get("show_charts", True):
                    img("media_source_bar", 6.8, 3.0)
                story.append(self._media_source_table(summary))
            else:
                para("No Google News mentions found for this period.", "small")
            points(SECTION_MEDIA_VOICE, limit=opts.get("max_points", 2))

        def r_recommendations(name, intro, opts):
            heading(name, intro)
            story.append(self._reco_table(by_section.get(SECTION_RECOMMENDATIONS, [])))

        renderers = {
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
        }
        def r_library(name, intro, opts, module_id):
            heading(name, intro)
            self._library_block(story, summary, module_id, opts, img, para)
            points(module_id, opts.get("max_points", 3))
            self._library_footer(story, summary, module_id, para)

        _render_sections(sections, renderers, r_library)

        heading("Appendix: methodology, definitions & data caveats",
               "How the data was collected and scored, and how far each number can be trusted.")
        for note in summary.data_quality.notes:
            para("• " + _esc(note), "small")
        para("<b>Unsupported sections (no backing data):</b>", "small")
        for name, need in summary.unsupported_sections.items():
            para(f"• {name}: requires {need}", "small")
        para("<b>KPI definitions:</b> Net sentiment = positive% − negative% over "
             "classified reviews. Share of voice = brand mentions / branded "
             "mentions. Complaints counted on negative/mixed reviews only.", "small")

        doc = SimpleDocTemplate(
            str(path), pagesize=self._pagesize,
            topMargin=self._margin_in * inch, bottomMargin=0.68 * inch,
            leftMargin=self._margin_in * inch, rightMargin=self._margin_in * inch,
            title=title,
        )
        doc.build(story, onFirstPage=self._cover_page, onLaterPages=self._footer_page)
        return str(path)

    # ── helpers ───────────────────────────────────────────────────────────

    def _cover_block(self, title, subtitle, body_line, cells, footnote):
        """The cover's text column -- confined to a fixed-width Table cell
        (not the full landscape frame width) so it can never run into the
        cover motif graphic on the right, regardless of title length.
        Matches the reference cover's structure exactly: eyebrow, title,
        subtitle, then plain (non-boxed) info lines and a small-print
        caveat, a big gap, then an accent rule and prepared-date caption --
        no KPI scorecard tiles on the cover itself (those appear on later
        section pages instead, same as the reference)."""
        from reportlab.platypus import Paragraph, Spacer, Table, TableStyle  # noqa: PLC0415
        S = self._styles
        now = datetime.now(timezone.utc)
        prepared = f"{now.day} {now.strftime('%B %Y')}"
        cells_line = " &nbsp;|&nbsp; ".join(f"{k}: {v}" for k, v in cells)
        inner = [
            Paragraph("GENERATED REPORT &nbsp;|&nbsp; LIVE ANALYTICS", S["cover_eyebrow"]),
            Paragraph(_esc(title), S["cover_title"]),
            Paragraph(subtitle, S["cover_subtitle"]),
            Spacer(1, 14),
            Paragraph(body_line, S["cover_body"]),
            Spacer(1, 4),
            Paragraph(cells_line, S["cover_body"]),
            Spacer(1, 4),
            Paragraph(footnote, S["cover_caption"]),
            Spacer(1, 52),
            self._accent_rule(),
            Spacer(1, 6),
            Paragraph(f"Prepared {prepared} &nbsp;|&nbsp; Confidential — internal analytics",
                     S["cover_caption"]),
        ]
        t = Table([[inner]], colWidths=[self._cover_col_in * self._inch])
        t.setStyle(TableStyle([
            ("LEFTPADDING", (0, 0), (-1, -1), 22), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ]))
        # Table defaults to hAlign="CENTER" in reportlab -- since this table
        # (cover_col_in wide) is narrower than the frame's full content width,
        # leaving the default centers it, pushing the whole cover text block
        # ~3in right of the margin instead of flush against it.
        t.hAlign = "LEFT"
        return t

    def _accent_rule(self, width=0.55, height=2.2, color=None):
        from reportlab.platypus import Table, TableStyle  # noqa: PLC0415
        color = color or PALETTE["coral"]
        t = Table([[""]], colWidths=[width * self._inch], rowHeights=[height])
        t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), self._colors.HexColor(color))]))
        return t

    def _chevron_mark(self, size=14, hues=None):
        from reportlab.graphics.shapes import Drawing, Polygon  # noqa: PLC0415
        hues = hues or [PALETTE["purple"], PALETTE["coral"], PALETTE["blue"]]
        d = Drawing(size, size)
        step = size * 0.32
        for i, hue in enumerate(hues):
            x0 = i * step
            d.add(Polygon(points=[x0, size, x0, 0, x0 + size * 0.58, size / 2],
                          fillColor=self._colors.HexColor(hue), strokeColor=None))
        return d

    def _bullet_mark(self, color):
        from reportlab.graphics.shapes import Drawing, Polygon  # noqa: PLC0415
        d = Drawing(9, 13)
        d.add(Polygon(points=[0, 13, 0, 0, 8, 6.5],
                      fillColor=self._colors.HexColor(color), strokeColor=None))
        return d

    def _cover_page(self, canvas, doc) -> None:
        canvas.saveState()
        w, h = self._pagesize
        canvas.setFillColor(self._colors.HexColor(PALETTE["ink"]))
        canvas.rect(0, 0, w, h, fill=1, stroke=0)
        self._cover_motif(canvas)
        canvas.restoreState()

    def _cover_motif(self, canvas) -> None:
        """Double-chevron graphic on the cover -- the exact shape traced
        from the reference report's own cover (see
        ``_COVER_MOTIF_TRIANGLES``), not a reconstructed approximation.
        Its coordinates are already in points on this page's 960x540
        geometry, clear of the cover text column (``_cover_col_in`` wide,
        started at the left margin)."""
        for hue_name, points in _COVER_MOTIF_TRIANGLES:
            path = canvas.beginPath()
            path.moveTo(*points[0])
            for x, y in points[1:]:
                path.lineTo(x, y)
            path.close()
            c = self._colors.HexColor(PALETTE[hue_name])
            canvas.setFillColor(c)
            canvas.setStrokeColor(c)
            canvas.setLineWidth(0.75)
            # Same-color stroke (not just fill) -- a hairline insurance
            # against any residual sub-point seam between facets that meet
            # at a shared vertex, without visibly changing the shape.
            canvas.drawPath(path, fill=1, stroke=1)

    def _footer_page(self, canvas, doc) -> None:
        c = self._colors
        inch = self._inch
        w, _h = self._pagesize
        m = self._margin_in * inch
        canvas.saveState()
        canvas.setStrokeColor(c.HexColor(PALETTE["border"]))
        canvas.setLineWidth(0.5)
        line_y = 0.42 * inch
        canvas.line(m, line_y, w - m, line_y)
        canvas.setFont(self._fonts["body"], 7)
        canvas.setFillColor(c.HexColor(PALETTE["ink_muted"]))
        left = (f"{getattr(self, '_report_title', 'Report')} | "
               f"{getattr(self, '_period_label', 'all')} | "
               f"{getattr(self, '_footer_note', 'All figures computed from scraped reviews')}")
        canvas.drawString(m, 0.26 * inch, left)
        badge_w, badge_h, radius = 0.78 * inch, 0.24 * inch, 0.07 * inch
        x = w - m - badge_w
        y = 0.16 * inch
        canvas.setFillColor(c.HexColor(PALETTE["ink"]))
        canvas.roundRect(x, y, badge_w, badge_h, radius, stroke=0, fill=1)
        canvas.setFillColor(c.white)
        canvas.setFont(self._fonts["body_bold"], 7)
        canvas.drawCentredString(x + badge_w / 2, y + 0.075 * inch, f"Page {doc.page}")
        canvas.restoreState()

    def _table_style(self):
        from reportlab.platypus import TableStyle  # noqa: PLC0415
        c = self._colors
        return TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), c.HexColor(PALETTE["surface"])),
            ("TEXTCOLOR", (0, 0), (-1, 0), c.HexColor(PALETTE["ink"])),
            ("FONTNAME", (0, 0), (-1, 0), self._fonts["body_bold"]),
            ("FONTNAME", (0, 1), (-1, -1), self._fonts["body"]),
            ("FONTSIZE", (0, 0), (-1, -1), 8),
            ("GRID", (0, 0), (-1, -1), 0.4, c.HexColor(PALETTE["border"])),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [c.white, c.HexColor("#FAFBFC")]),
        ])

    def _section_intro(self, text, *, width=None):
        from reportlab.platypus import Paragraph, Table, TableStyle  # noqa: PLC0415
        c = self._colors
        width = width if width is not None else self._content_w_in
        t = Table([[Paragraph(f"<b>What it tells the client:</b> {_esc(text)}", self._styles["intro"])]],
                  colWidths=[width * self._inch])
        t.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), c.HexColor(PALETTE["surface"])),
            ("TOPPADDING", (0, 0), (-1, -1), 7),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
            ("LEFTPADDING", (0, 0), (-1, -1), 10),
            ("RIGHTPADDING", (0, 0), (-1, -1), 10),
        ]))
        return t

    def _scorecard(self, cells, *, col_width=1.5):
        from reportlab.platypus import Paragraph, Table, TableStyle  # noqa: PLC0415
        c = self._colors
        row = []
        for cell in cells:
            k, v, delta = (*cell, None)[:3] if len(cell) == 2 else cell
            txt = (f'<font name="{self._fonts["body"]}" size=7.5 color="{PALETTE["ink_muted"]}">{k}</font><br/>'
                  f'<font name="{self._fonts["heading_bold"]}" size=18 color="{PALETTE["ink"]}">{v}</font>')
            if delta:
                txt += f'<br/><font size=7.5 color="{PALETTE["ink_muted"]}">{delta}</font>'
            row.append(Paragraph(txt, self._styles["kpi"]))
        t = Table([row], colWidths=[col_width * self._inch] * len(cells))
        t.setStyle(TableStyle([
            ("BOX", (0, 0), (-1, -1), 0.6, c.HexColor(PALETTE["border"])),
            ("INNERGRID", (0, 0), (-1, -1), 0.6, c.HexColor(PALETTE["border"])),
            ("BACKGROUND", (0, 0), (-1, -1), c.white),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("ALIGN", (0, 0), (-1, -1), "CENTER"),
            ("TOPPADDING", (0, 0), (-1, -1), 10),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 10),
        ]))
        # Table defaults to hAlign="CENTER" -- when the cells don't add up to
        # the full frame width (e.g. the default col_width=1.5 case), leaving
        # that default would center the tile row in the page instead of
        # keeping it flush with the rest of the left-aligned content.
        t.hAlign = "LEFT"
        return t

    def _brand_table(self, summary):
        from reportlab.platypus import Paragraph, Table  # noqa: PLC0415
        cell = self._styles["table_cell"]
        head = ["Brand", "Mentions", "SoV %", "Net sent.", "Pos %", "Neg %", "Rating"]
        rows = [[Paragraph(_esc(b.brand), cell), b.mentions, b.share_of_voice_pct, b.net_sentiment,
                 b.positive_pct, b.negative_pct, b.average_rating]
                for b in summary.brand_metrics[:12]]
        other = 1.5 + 1.4 + 1.5 + 1.3 + 1.3 + 1.2
        t = Table([head, *rows], colWidths=[
            (self._content_w_in - other) * self._inch,
            1.5 * self._inch, 1.4 * self._inch, 1.5 * self._inch,
            1.3 * self._inch, 1.3 * self._inch, 1.2 * self._inch,
        ])
        t.setStyle(self._table_style())
        return t

    def _channel_table(self, summary):
        from reportlab.platypus import Paragraph, Table  # noqa: PLC0415
        cell = self._styles["table_cell"]
        head = ["Platform", "Posts", "Share %", "Likes", "Comments", "Shares", "Net sent."]
        rows = [[Paragraph(_esc(c.platform), cell), c.posts, c.share_of_posts_pct,
                 c.likes, c.comments, c.shares, c.net_sentiment]
                for c in summary.channel_summary]
        other = 1.1 * 6
        t = Table([head, *rows], colWidths=[
            (self._content_w_in - other) * self._inch,
            1.1 * self._inch, 1.1 * self._inch, 1.1 * self._inch,
            1.1 * self._inch, 1.1 * self._inch, 1.1 * self._inch,
        ])
        t.setStyle(self._table_style())
        return t

    def _influencer_tier_table(self, summary):
        from reportlab.platypus import Paragraph, Table  # noqa: PLC0415
        cell = self._styles["table_cell"]
        head = ["Tier", "Posts", "Total followers", "Net sentiment"]
        rows = [[Paragraph(_esc(m.tier), cell), m.posts, m.total_followers, m.net_sentiment]
                for m in summary.influencer_summary.by_tier]
        other = 1.5 + 1.8 + 1.5
        t = Table([head, *rows], colWidths=[
            (self._content_w_in - other) * self._inch,
            1.5 * self._inch, 1.8 * self._inch, 1.5 * self._inch,
        ])
        t.setStyle(self._table_style())
        return t

    def _promotion_table(self, summary):
        from reportlab.platypus import Paragraph, Table  # noqa: PLC0415
        cell = self._styles["table_cell"]
        head = ["Promotion type", "Products", "Reviews", "Avg. discount %", "Net sentiment"]
        rows = [[Paragraph(_esc(p.promotion_type), cell), p.product_count, p.review_count,
                 p.average_discount_pct, p.net_sentiment]
                for p in summary.promotion_summary]
        other = 1.3 + 1.3 + 1.6 + 1.5
        t = Table([head, *rows], colWidths=[
            (self._content_w_in - other) * self._inch,
            1.3 * self._inch, 1.3 * self._inch, 1.6 * self._inch, 1.5 * self._inch,
        ])
        t.setStyle(self._table_style())
        return t

    def _aftersales_table(self, summary):
        from reportlab.platypus import Paragraph, Table  # noqa: PLC0415
        cell = self._styles["table_cell"]
        head = ["Theme", "Mentions", "Negative share %", "Net sentiment"]
        rows = [[Paragraph(_esc(m.category), cell), m.mentions, m.negative_share_pct, m.net_sentiment]
                for m in summary.aftersales_summary]
        other = 1.5 + 1.8 + 1.5
        t = Table([head, *rows], colWidths=[
            (self._content_w_in - other) * self._inch,
            1.5 * self._inch, 1.8 * self._inch, 1.5 * self._inch,
        ])
        t.setStyle(self._table_style())
        return t

    def _whitespace_table(self, summary):
        from reportlab.platypus import Paragraph, Table  # noqa: PLC0415
        cell = self._styles["table_cell"]
        head = ["Theme", "Client net sent.", "Competitor net sent.", "Gap score"]
        rows = [[Paragraph(_esc(g.theme), cell), g.client_net_sentiment,
                 g.competitor_net_sentiment, g.gap_score]
                for g in summary.whitespace_summary]
        other = 1.6 + 1.8 + 1.4
        t = Table([head, *rows], colWidths=[
            (self._content_w_in - other) * self._inch,
            1.6 * self._inch, 1.8 * self._inch, 1.4 * self._inch,
        ])
        t.setStyle(self._table_style())
        return t

    def _outlook_table(self, summary):
        from reportlab.platypus import Paragraph, Table  # noqa: PLC0415
        cell = self._styles["table_cell"]
        head = ["Dimension", "Method", "Projected value", "Trailing delta %", "Zone"]
        rows = [[Paragraph(_esc(p.dimension), cell), p.method,
                 p.projected_value if p.projected_value is not None else "—",
                 p.trailing_delta_pct if p.trailing_delta_pct is not None else "—", p.zone]
                for p in summary.outlook_summary.points]
        other = 1.6 + 1.6 + 1.6 + 1.2
        t = Table([head, *rows], colWidths=[
            (self._content_w_in - other) * self._inch,
            1.6 * self._inch, 1.6 * self._inch, 1.6 * self._inch, 1.2 * self._inch,
        ])
        t.setStyle(self._table_style())
        return t

    def _media_source_table(self, summary):
        from reportlab.platypus import Paragraph, Table  # noqa: PLC0415
        cell = self._styles["table_cell"]
        head = ["Source", "Mentions", "Share %", "Net sentiment"]
        rows = [[Paragraph(_esc(s.source_name), cell), s.mentions,
                 s.share_of_mentions_pct, s.net_sentiment]
                for s in summary.media_summary.by_source]
        other = 1.5 + 1.8 + 1.5
        t = Table([head, *rows], colWidths=[
            (self._content_w_in - other) * self._inch,
            1.5 * self._inch, 1.8 * self._inch, 1.5 * self._inch,
        ])
        t.setStyle(self._table_style())
        return t

    def _reco_table(self, recs):
        from reportlab.platypus import Paragraph, Table  # noqa: PLC0415
        cell = self._styles["table_cell"]
        head = ["Area", "Recommendation", "Pri", "Impact", "Effort"]
        rows = []
        for r in recs:
            rows.append([
                Paragraph(_esc(r.get("area", "")), cell),
                Paragraph(_esc(r.get("recommendation", "")), cell),
                r.get("priority", ""), r.get("impact", ""), r.get("effort", ""),
            ])
        if not rows:
            rows = [["—", Paragraph("No recommendations generated.", cell), "", "", ""]]
        other = 1.6 + 0.9 + 1.1 + 1.1
        t = Table([head, *rows], colWidths=[
            1.6 * self._inch, (self._content_w_in - other) * self._inch,
            0.9 * self._inch, 1.1 * self._inch, 1.1 * self._inch,
        ])
        t.setStyle(self._table_style())
        return t


    # ── pricing/availability/seller domain ──────────────────────────────────

    def _generate_pricing(self, summary: ReportSummary, path: str | Path, title: str,
                          charts: dict[str, bytes] | None, sections: list[dict],
                          insights: list[dict] | None = None) -> str:
        """Separate body from _generate_review: a pricing summary leaves every
        review-only field (sentiment_summary, brand_metrics, ...) at its empty
        default, so reusing the review layout would render a review report
        with every number zeroed out instead of a correct pricing one."""
        from reportlab.platypus import (  # noqa: PLC0415
            Image, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle,
        )

        charts = charts or {}
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._report_title = title
        self._period_label = (f"{summary.filters.start_date or 'all'} to "
                              f"{summary.filters.end_date or 'all'}")
        self._footer_note = "All figures computed from scraped product & retailer data"

        S = self._styles
        F = self._fonts
        inch = self._inch
        cw = self._content_w_in
        story: list = []
        sec = _Counter()

        def para(text, style="body"):
            story.append(Paragraph(text, S[style]))

        def img(name, w=4.6, h=3.0):
            data = charts.get(name)
            if data:
                story.append(Image(io.BytesIO(data), width=w * inch, height=h * inch))
                story.append(Spacer(1, 6))

        def heading(text, intro=None):
            n = sec.next()
            if n > 1:
                story.append(PageBreak())
            mark = self._chevron_mark()
            label = Paragraph(
                f'<font color="{PALETTE["ink_muted"]}" size=8>SECTION {n:02d}</font><br/>'
                f'<font name="{F["heading_bold"]}" color="{PALETTE["ink"]}" size=14>{_esc(text)}</font>',
                S["label"],
            )
            tbl = Table([[mark, label]], colWidths=[0.35 * inch, (cw - 0.35) * inch])
            tbl.setStyle(TableStyle([
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
            ]))
            story.append(Spacer(1, 10))
            story.append(tbl)
            story.append(Spacer(1, 5))
            if intro:
                story.append(self._section_intro(intro))
            story.append(Spacer(1, 8))

        cov = summary.data_coverage
        pricing = summary.pricing_summary
        spreads = [m.price_spread_pct for m in pricing if m.price_spread_pct is not None]
        avg_spread = round(sum(spreads) / len(spreads), 2) if spreads else None

        story.append(Spacer(1, 55))
        story.append(self._cover_block(
            title, "Pricing & Competitive Intelligence Report",
            f"Generated from {cov.total_products} product listing(s) across "
            f"{cov.platforms} platform(s) and {cov.brands} brand(s). "
            f"Period: {self._period_label}.",
            [("Products compared", str(len(pricing))),
             ("Listings scanned", str(cov.total_products)),
             ("Avg price spread", f"{avg_spread}%" if avg_spread is not None else "—"),
             ("Platforms", str(cov.platforms))],
            "All figures are computed in Python directly from scraped product and "
            "retailer data -- point-in-time, not a historical trend.",
        ))
        story.append(PageBreak())

        heading("Report scope & coverage",
               "Exactly what is covered in the figures that follow.")
        story.append(self._scorecard([
            ("Products compared", str(len(pricing))),
            ("Listings scanned", str(cov.total_products)),
            ("Platforms", str(cov.platforms)),
            ("Brands", str(cov.brands)),
            ("Categories", str(cov.categories)),
        ], col_width=cw / 5 - 0.12))
        story.append(Spacer(1, 8))

        def r_price(name, intro, opts):
            heading(name, intro)
            if opts.get("show_charts", True):
                img("price_spread_bar", 7.5, 3.0)
            story.append(self._pricing_table(pricing))

        def r_availability(name, intro, opts):
            heading(name, intro)
            if opts.get("show_charts", True):
                img("availability_stack", 7.5, 2.9)
            story.append(self._availability_table(summary.availability_summary))

        def r_sellers(name, intro, opts):
            heading(name, intro)
            if opts.get("show_charts", True):
                img("seller_competitiveness_bar", 7.5, 3.0)
            story.append(self._seller_table(summary.seller_summary))

        def r_library(name, intro, opts, module_id):
            heading(name, intro)
            self._library_block(story, summary, module_id, opts, img, para)
            for p in [i for i in insights or [] if i.get("section") == module_id][:opts.get("max_points", 3)]:
                text = f"• <b>{_esc(p.get('title'))}:</b> {_esc(p.get('observation'))}"
                if p.get("business_implication"):
                    text += f" {_esc(p['business_implication'])}"
                para(text, "bullet")
            story.append(Spacer(1, 6))
            self._library_footer(story, summary, module_id, para)

        _render_sections(sections, {
            SECTION_PRICE_COMPARISON: r_price,
            SECTION_AVAILABILITY: r_availability,
            SECTION_SELLER_COMPARISON: r_sellers,
        }, r_library)

        heading("Appendix: methodology & data caveats",
               "How the data was collected, and how far each number can be trusted.")
        for note in summary.data_quality.notes:
            para("• " + _esc(note), "small")
        para("<b>Note:</b> prices are point-in-time (as of each listing's last scrape), "
             "not a historical trend. Price spread % = (max - min) / min across matched "
             "listings for the same grouped product.", "small")

        doc = SimpleDocTemplate(
            str(path), pagesize=self._pagesize,
            topMargin=self._margin_in * inch, bottomMargin=0.68 * inch,
            leftMargin=self._margin_in * inch, rightMargin=self._margin_in * inch,
            title=title,
        )
        doc.build(story, onFirstPage=self._cover_page, onLaterPages=self._footer_page)
        return str(path)

    # ── module library sections ──────────────────────────────────────────

    def _library_block(self, story, summary, module_id, opts, img, para) -> bool:
        """KPI tiles, chart and table of a module-library result. Returns
        False (after a note) when the module has no usable result."""
        from reportlab.platypus import Paragraph, Spacer, Table  # noqa: PLC0415
        res = (summary.module_results or {}).get(module_id) or {}
        if res.get("status") != "ok":
            reason = res.get("reason") or "the analysis was not computed for this summary"
            para(f"<i>Not enough data for this analysis: {_esc(reason)}.</i>", "small")
            return False
        kpis = res.get("kpis") or []
        if kpis:
            story.append(self._scorecard([(k["label"], fmt_value(k.get("value"), k.get("unit", "")))
                                          for k in kpis],
                                         col_width=self._content_w_in / len(kpis) - 0.12))
            story.append(Spacer(1, 8))
        chart = res.get("chart") or {}
        if opts.get("show_charts", True) and chart.get("values"):
            n = len(chart["values"])
            img(f"lib:{module_id}", 6.4, max(2.2, 0.32 * n + 1.0))
        table = res.get("table") or {}
        if table.get("rows"):
            S = self._styles
            head = [Paragraph(f"<b>{_esc(c)}</b>", S["table_cell"]) for c in table["columns"]]
            body = [[Paragraph(_esc(fmt_value(v)), S["table_cell"]) for v in row] for row in table["rows"]]
            width = self._content_w_in / len(table["columns"]) * self._inch
            t = Table([head] + body, colWidths=[width] * len(table["columns"]), repeatRows=1)
            t.setStyle(self._table_style())
            para(f"<b>{_esc(table.get('title'))}</b>", "body")
            story.append(Spacer(1, 4))
            story.append(t)
            story.append(Spacer(1, 8))
        return True

    def _library_footer(self, story, summary, module_id, para) -> None:
        res = (summary.module_results or {}).get(module_id) or {}
        if res.get("status") != "ok":
            return
        ev = res.get("evidence") or []
        if ev:
            para("<b>Example mentions</b>", "small")
            for e in ev[:3]:
                src = " · ".join(x for x in (e.get("brand"), e.get("platform")) if x)
                para(f"“{_esc(e.get('text'))}”" + (f" <i>({_esc(src)})</i>" if src else ""), "small")
        for note in res.get("notes") or []:
            para(f"<i>Method: {_esc(note)}</i>", "small")
        para(f"<i>Records analysed: {res.get('records_analysed', 0)}.</i>", "small")

    def _pricing_table(self, pricing):
        from reportlab.platypus import Paragraph, Table  # noqa: PLC0415
        cell = self._styles["table_cell"]
        head = ["Product", "Brand", "Listings", "Min", "Max", "Spread %", "Cheapest"]
        rows = [[Paragraph(_esc(m.product_name or m.group_key), cell), Paragraph(_esc(m.brand or "—"), cell),
                 m.listing_count, m.min_price, m.max_price, m.price_spread_pct, m.cheapest_platform]
                for m in pricing[:20]]
        if not rows:
            rows = [["—", "—", "—", "—", "—", "—", "—"]]
        other = 1.4 + 0.85 + 0.85 + 0.85 + 0.95 + 1.3
        t = Table([head, *rows], colWidths=[
            (self._content_w_in - other) * self._inch, 1.4 * self._inch,
            0.85 * self._inch, 0.85 * self._inch, 0.85 * self._inch,
            0.95 * self._inch, 1.3 * self._inch,
        ])
        t.setStyle(self._table_style())
        return t

    def _availability_table(self, availability):
        from reportlab.platypus import Table  # noqa: PLC0415
        head = ["Platform", "In stock", "Out of stock", "Partial", "Unknown", "In-stock %"]
        rows = [[m.platform, m.in_stock, m.out_of_stock, m.partially_available,
                 m.unknown, m.in_stock_pct] for m in availability]
        if not rows:
            rows = [["—", "—", "—", "—", "—", "—"]]
        t = Table([head, *rows], colWidths=[self._content_w_in / 6 * self._inch] * 6)
        t.setStyle(self._table_style())
        return t

    def _seller_table(self, sellers):
        from reportlab.platypus import Paragraph, Table  # noqa: PLC0415
        cell = self._styles["table_cell"]
        head = ["Seller", "Platform", "Listings", "Avg price", "Vs. group avg %", "Rating"]
        rows = [[Paragraph(_esc(m.seller), cell), m.platform, m.listing_count, m.average_price,
                 m.price_competitiveness_pct, m.seller_rating] for m in sellers[:20]]
        if not rows:
            rows = [["—", "—", "—", "—", "—", "—"]]
        other = 1.3 + 1.0 + 1.3 + 1.6 + 1.0
        t = Table([head, *rows], colWidths=[
            (self._content_w_in - other) * self._inch, 1.3 * self._inch,
            1.0 * self._inch, 1.3 * self._inch, 1.6 * self._inch, 1.0 * self._inch,
        ])
        t.setStyle(self._table_style())
        return t


def _render_sections(sections: list[dict], renderers: dict, library_renderer=None) -> None:
    """Call each configured section's handler block in report order. A
    module-library handler goes to ``library_renderer``. A handler without a
    block in this generator is skipped (logged): its data is not part of
    this report kind."""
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


class _Counter:
    def __init__(self) -> None:
        self.n = 0

    def next(self) -> int:
        self.n += 1
        return self.n


def _esc(text) -> str:
    if text is None:
        return ""
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
