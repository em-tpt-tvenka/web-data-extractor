"""PDF report via ReportLab Platypus. Imported lazily; ``available`` is False
when ReportLab is not installed (the service then still produces Excel).

Visual design matches the reference social-listening report: a dark cover
page, colored chevron section marks, a light-gray "What it tells the
client:" callout under every section header, chevron-bulleted insights,
Poppins/Carlito typography and a composed footer. ``PALETTE`` in
constants.py is the single source of truth for every color used here.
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

_log = get_logger("reporting.pdf")
_FONT_DIR = Path(__file__).resolve().parent.parent / "assets" / "fonts"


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
        from reportlab.lib.pagesizes import A4  # noqa: PLC0415
        from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet  # noqa: PLC0415
        from reportlab.lib.units import inch, mm  # noqa: PLC0415
        self._colors = colors
        self._A4 = A4
        self._inch = inch
        self._mm = mm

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
                                           fontSize=9, textColor=colors.HexColor("#B8BEC9"),
                                           alignment=TA_LEFT, spaceAfter=10),
            "cover_title": ParagraphStyle("ct", parent=base["Title"], fontName=F["heading_bold"],
                                         fontSize=28, leading=33, textColor=white,
                                         alignment=TA_LEFT, spaceAfter=4),
            "cover_subtitle": ParagraphStyle("cs", parent=base["BodyText"], fontName=F["heading"],
                                            fontSize=13, leading=18, textColor=colors.HexColor("#D7DCE3"),
                                            spaceAfter=10),
            "cover_body": ParagraphStyle("cb", parent=base["BodyText"], fontName=F["body"],
                                        fontSize=9.5, leading=14, textColor=colors.HexColor("#C9CDD6")),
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
            "intro": ParagraphStyle("in", parent=base["BodyText"], fontName=F["body"],
                                    fontSize=8.5, leading=12, textColor=ink),
        }

    # ── public ───────────────────────────────────────────────────────────

    def generate(self, summary: ReportSummary, insights: list[dict],
                 charts: dict[str, bytes], path: str | Path, title: str) -> str:
        if not self.available:
            raise RuntimeError("ReportLab is not installed")
        if summary.summary_type in PRICING_SUMMARY_TYPES:
            return self._generate_pricing(summary, path, title)
        return self._generate_review(summary, insights, charts, path, title)

    def _generate_review(self, summary: ReportSummary, insights: list[dict],
                          charts: dict[str, bytes], path: str | Path, title: str) -> str:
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
        story: list = []
        sec = _Counter()

        def img(name, w=4.6, h=3.0):
            data = charts.get(name)
            if data:
                story.append(Image(io.BytesIO(data), width=w * inch, height=h * inch))
                story.append(Spacer(1, 6))

        def para(text, style="body"):
            story.append(Paragraph(text, S[style]))

        def heading(text, intro=None):
            n = sec.next()
            mark = self._chevron_mark()
            label = Paragraph(
                f'<font color="{PALETTE["ink_muted"]}" size=8>SECTION {n:02d}</font><br/>'
                f'<font name="{F["heading_bold"]}" color="{PALETTE["ink"]}" size=14>{_esc(text)}</font>',
                S["label"],
            )
            tbl = Table([[mark, label]], colWidths=[0.3 * inch, 6.38 * inch])
            tbl.setStyle(TableStyle([
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
            ]))
            story.append(Spacer(1, 12))
            story.append(tbl)
            story.append(Spacer(1, 5))
            if intro:
                story.append(self._section_intro(intro))
            story.append(Spacer(1, 8))

        def points(section):
            items = by_section.get(section, [])[:3]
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
            t = Table(rows, colWidths=[0.22 * inch, 6.46 * inch])
            t.setStyle(TableStyle([
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ]))
            story.append(t)
            story.append(Spacer(1, 8))

        def executive_cards(section):
            items = by_section.get(section, [])[:6]
            if not items:
                return
            cards = []
            for i, p in enumerate(items, start=1):
                txt = (f'<font name="{F["heading_bold"]}" size=10 color="{PALETTE["ink"]}">'
                      f'{i}. {_esc(p.get("title"))}</font><br/><br/>{_esc(p.get("observation"))}')
                if p.get("business_implication"):
                    txt += (f'<br/><br/><font color="{PALETTE["ink_muted"]}">'
                           f'<b>So what:</b> {_esc(p["business_implication"])}</font>')
                inner = Table([[Paragraph(txt, S["card"])]], colWidths=[3.2 * inch])
                inner.setStyle(TableStyle([
                    ("BACKGROUND", (0, 0), (-1, -1), self._colors.HexColor(PALETTE["surface"])),
                    ("TOPPADDING", (0, 0), (-1, -1), 10), ("BOTTOMPADDING", (0, 0), (-1, -1), 10),
                    ("LEFTPADDING", (0, 0), (-1, -1), 10), ("RIGHTPADDING", (0, 0), (-1, -1), 10),
                ]))
                cards.append(inner)
            rows = [cards[i:i + 2] for i in range(0, len(cards), 2)]
            if rows and len(rows[-1]) == 1:
                rows[-1].append("")
            grid = Table(rows, colWidths=[3.3 * inch, 3.3 * inch])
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
        story.append(Spacer(1, 70))
        story.append(Paragraph("SAMPLE REPORT &nbsp;|&nbsp; GENERATED ANALYTICS", S["cover_eyebrow"]))
        story.append(Paragraph(_esc(title), S["cover_title"]))
        story.append(Paragraph("Retail Review Analytics Report", S["cover_subtitle"]))
        story.append(Spacer(1, 16))
        story.append(Paragraph(
            f"Generated from {cov.total_reviews} marketplace reviews across "
            f"{cov.platforms} platform(s) and {cov.brands} brand(s). "
            f"Period: {self._period_label}.", S["cover_body"]))
        story.append(Spacer(1, 22))
        story.append(self._scorecard([
            ("Reviews analysed", str(cov.total_reviews)),
            ("Net sentiment", str(cov_ss.net_sentiment)),
            ("Avg rating", str(cov_ss.average_rating)),
            ("Platforms", str(cov.platforms)),
        ], col_width=1.6))
        story.append(Spacer(1, 16))
        story.append(Paragraph(
            "All figures are computed in Python from scraped reviews; narrative is "
            "validated against those figures.", S["cover_body"]))
        story.append(PageBreak())

        # ── body ────────────────────────────────────────────────────────
        heading("Report scope & coverage",
               "Exactly what is covered in the figures that follow, so every number "
               "that follows can be read in context.")
        scope_rows = [
            ["Reviews analysed", str(cov.total_reviews)],
            ["Unique reviews", str(cov.unique_reviews)],
            ["Products", str(cov.total_products)],
            ["Brands", str(cov.brands)],
            ["Platforms", str(cov.platforms)],
            ["With rating / text / date",
             f"{cov.reviews_with_rating} / {cov.reviews_with_text} / {cov.reviews_with_date}"],
        ]
        story.append(self._kv_table(scope_rows))
        story.append(Spacer(1, 8))

        heading("Executive summary", SECTION_INTROS.get(SECTION_EXECUTIVE_SUMMARY))
        executive_cards(SECTION_EXECUTIVE_SUMMARY)

        heading("KPI scorecard", SECTION_INTROS.get(SECTION_SCORECARD))
        ss = summary.sentiment_summary
        story.append(self._scorecard([
            ("Net sentiment", str(ss.net_sentiment)),
            ("Positive %", str(ss.positive_pct)),
            ("Negative %", str(ss.negative_pct)),
            ("Avg rating", str(ss.average_rating)),
        ]))
        img("sentiment_donut", 3.8, 2.9)

        heading("Brand comparison", SECTION_INTROS.get(SECTION_BRAND_COMPARISON))
        if summary.brand_metrics:
            img("share_of_voice", 3.8, 2.9)
            img("brand_net_sentiment", 5.0, 3.0)
            story.append(self._brand_table(summary))
        points(SECTION_BRAND_COMPARISON)

        heading("Sentiment analysis", SECTION_INTROS.get(SECTION_SENTIMENT))
        img("monthly_trend", 5.4, 2.8)
        points(SECTION_SENTIMENT)

        heading("Category & topic insights", SECTION_INTROS.get(SECTION_CATEGORY))
        img("theme_bubbles", 4.6, 3.0)
        img("topic_bar", 5.0, 3.0)
        points(SECTION_CATEGORY)

        heading("Complaint analysis", SECTION_INTROS.get(SECTION_COMPLAINT))
        img("complaint_bar", 5.0, 2.9)
        points(SECTION_COMPLAINT)

        heading("Risk & crisis watch", SECTION_INTROS.get(SECTION_RISK))
        img("risk_quadrant", 5.0, 3.2)
        points(SECTION_RISK)

        heading("Recommendations", SECTION_INTROS.get(SECTION_RECOMMENDATIONS))
        story.append(self._reco_table(by_section.get(SECTION_RECOMMENDATIONS, [])))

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
            str(path), pagesize=self._A4,
            topMargin=18 * self._mm, bottomMargin=16 * self._mm,
            leftMargin=16 * self._mm, rightMargin=16 * self._mm,
            title=title,
        )
        doc.build(story, onFirstPage=self._cover_page, onLaterPages=self._footer_page)
        return str(path)

    # ── helpers ───────────────────────────────────────────────────────────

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
        w, h = self._A4
        canvas.setFillColor(self._colors.HexColor(PALETTE["ink"]))
        canvas.rect(0, 0, w, h, fill=1, stroke=0)
        canvas.restoreState()

    def _footer_page(self, canvas, doc) -> None:
        c = self._colors
        canvas.saveState()
        canvas.setStrokeColor(c.HexColor(PALETTE["border"]))
        canvas.setLineWidth(0.5)
        canvas.line(16 * self._mm, 13 * self._mm, 194 * self._mm, 13 * self._mm)
        canvas.setFont(self._fonts["body"], 7)
        canvas.setFillColor(c.HexColor(PALETTE["ink_muted"]))
        left = (f"{getattr(self, '_report_title', 'Report')} | "
               f"{getattr(self, '_period_label', 'all')} | "
               f"{getattr(self, '_footer_note', 'All figures computed from scraped reviews')}")
        canvas.drawString(16 * self._mm, 9 * self._mm, left)
        badge_w, badge_h, radius = 18 * self._mm, 6 * self._mm, 2 * self._mm
        x = 194 * self._mm - badge_w
        y = 6.5 * self._mm
        canvas.setFillColor(c.HexColor(PALETTE["ink"]))
        canvas.roundRect(x, y, badge_w, badge_h, radius, stroke=0, fill=1)
        canvas.setFillColor(c.white)
        canvas.setFont(self._fonts["body_bold"], 7)
        canvas.drawCentredString(x + badge_w / 2, y + 1.9 * self._mm, f"Page {doc.page}")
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

    def _section_intro(self, text, *, width=6.68):
        from reportlab.platypus import Paragraph, Table, TableStyle  # noqa: PLC0415
        c = self._colors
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

    def _kv_table(self, rows):
        from reportlab.platypus import Table  # noqa: PLC0415
        t = Table([["Metric", "Value"], *rows], colWidths=[2.4 * self._inch, 3.6 * self._inch])
        t.setStyle(self._table_style())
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
        return t

    def _brand_table(self, summary):
        from reportlab.platypus import Table  # noqa: PLC0415
        head = ["Brand", "Mentions", "SoV %", "Net sent.", "Pos %", "Neg %", "Rating"]
        rows = [[b.brand, b.mentions, b.share_of_voice_pct, b.net_sentiment,
                 b.positive_pct, b.negative_pct, b.average_rating]
                for b in summary.brand_metrics[:12]]
        t = Table([head, *rows])
        t.setStyle(self._table_style())
        return t

    def _reco_table(self, recs):
        from reportlab.platypus import Paragraph, Table  # noqa: PLC0415
        head = ["Area", "Recommendation", "Pri", "Impact", "Effort"]
        rows = []
        for r in recs:
            rows.append([
                r.get("area", ""),
                Paragraph(_esc(r.get("recommendation", "")), self._styles["small"]),
                r.get("priority", ""), r.get("impact", ""), r.get("effort", ""),
            ])
        if not rows:
            rows = [["—", Paragraph("No recommendations generated.", self._styles["small"]),
                     "", "", ""]]
        t = Table([head, *rows],
                  colWidths=[1.1 * self._inch, 3.0 * self._inch, 0.5 * self._inch,
                             0.7 * self._inch, 0.7 * self._inch])
        t.setStyle(self._table_style())
        return t


    # ── pricing/availability/seller domain ──────────────────────────────────

    def _generate_pricing(self, summary: ReportSummary, path: str | Path, title: str) -> str:
        """Separate body from _generate_review: a pricing summary leaves every
        review-only field (sentiment_summary, brand_metrics, ...) at its empty
        default, so reusing the review layout would render a review report
        with every number zeroed out instead of a correct pricing one."""
        from reportlab.platypus import (  # noqa: PLC0415
            PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle,
        )

        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._report_title = title
        self._period_label = (f"{summary.filters.start_date or 'all'} to "
                              f"{summary.filters.end_date or 'all'}")
        self._footer_note = "All figures computed from scraped product & retailer data"

        S = self._styles
        F = self._fonts
        inch = self._inch
        story: list = []
        sec = _Counter()

        def para(text, style="body"):
            story.append(Paragraph(text, S[style]))

        def heading(text, intro=None):
            n = sec.next()
            mark = self._chevron_mark()
            label = Paragraph(
                f'<font color="{PALETTE["ink_muted"]}" size=8>SECTION {n:02d}</font><br/>'
                f'<font name="{F["heading_bold"]}" color="{PALETTE["ink"]}" size=14>{_esc(text)}</font>',
                S["label"],
            )
            tbl = Table([[mark, label]], colWidths=[0.3 * inch, 6.38 * inch])
            tbl.setStyle(TableStyle([
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
            ]))
            story.append(Spacer(1, 12))
            story.append(tbl)
            story.append(Spacer(1, 5))
            if intro:
                story.append(self._section_intro(intro))
            story.append(Spacer(1, 8))

        cov = summary.data_coverage
        pricing = summary.pricing_summary
        spreads = [m.price_spread_pct for m in pricing if m.price_spread_pct is not None]
        avg_spread = round(sum(spreads) / len(spreads), 2) if spreads else None

        story.append(Spacer(1, 70))
        story.append(Paragraph("SAMPLE REPORT &nbsp;|&nbsp; GENERATED ANALYTICS", S["cover_eyebrow"]))
        story.append(Paragraph(_esc(title), S["cover_title"]))
        story.append(Paragraph("Pricing & Competitive Intelligence Report", S["cover_subtitle"]))
        story.append(Spacer(1, 16))
        story.append(Paragraph(
            f"Generated from {cov.total_products} product listing(s) across "
            f"{cov.platforms} platform(s) and {cov.brands} brand(s). "
            f"Period: {self._period_label}.", S["cover_body"]))
        story.append(Spacer(1, 22))
        story.append(self._scorecard([
            ("Products compared", str(len(pricing))),
            ("Listings scanned", str(cov.total_products)),
            ("Avg price spread", f"{avg_spread}%" if avg_spread is not None else "—"),
            ("Platforms", str(cov.platforms)),
        ], col_width=1.6))
        story.append(Spacer(1, 16))
        story.append(Paragraph(
            "All figures are computed in Python directly from scraped product and "
            "retailer data -- point-in-time, not a historical trend.", S["cover_body"]))
        story.append(PageBreak())

        heading("Report scope & coverage",
               "Exactly what is covered in the figures that follow.")
        story.append(self._kv_table([
            ["Products compared", str(len(pricing))],
            ["Listings scanned", str(cov.total_products)],
            ["Platforms", str(cov.platforms)],
            ["Brands", str(cov.brands)],
            ["Categories", str(cov.categories)],
        ]))
        story.append(Spacer(1, 8))

        heading("Price comparison across platforms & sellers",
               SECTION_INTROS.get(SECTION_PRICE_COMPARISON))
        story.append(self._pricing_table(pricing))

        heading("Availability by platform", SECTION_INTROS.get(SECTION_AVAILABILITY))
        story.append(self._availability_table(summary.availability_summary))

        heading("Seller comparison", SECTION_INTROS.get(SECTION_SELLER_COMPARISON))
        story.append(self._seller_table(summary.seller_summary))

        heading("Appendix: methodology & data caveats",
               "How the data was collected, and how far each number can be trusted.")
        for note in summary.data_quality.notes:
            para("• " + _esc(note), "small")
        para("<b>Note:</b> prices are point-in-time (as of each listing's last scrape), "
             "not a historical trend. Price spread % = (max - min) / min across matched "
             "listings for the same grouped product.", "small")

        doc = SimpleDocTemplate(
            str(path), pagesize=self._A4,
            topMargin=18 * self._mm, bottomMargin=16 * self._mm,
            leftMargin=16 * self._mm, rightMargin=16 * self._mm,
            title=title,
        )
        doc.build(story, onFirstPage=self._cover_page, onLaterPages=self._footer_page)
        return str(path)

    def _pricing_table(self, pricing):
        from reportlab.platypus import Table  # noqa: PLC0415
        head = ["Product", "Brand", "Listings", "Min", "Max", "Spread %", "Cheapest"]
        rows = [[m.product_name or m.group_key, m.brand or "—", m.listing_count,
                 m.min_price, m.max_price, m.price_spread_pct, m.cheapest_platform]
                for m in pricing[:20]]
        if not rows:
            rows = [["—", "—", "—", "—", "—", "—", "—"]]
        t = Table([head, *rows])
        t.setStyle(self._table_style())
        return t

    def _availability_table(self, availability):
        from reportlab.platypus import Table  # noqa: PLC0415
        head = ["Platform", "In stock", "Out of stock", "Partial", "Unknown", "In-stock %"]
        rows = [[m.platform, m.in_stock, m.out_of_stock, m.partially_available,
                 m.unknown, m.in_stock_pct] for m in availability]
        if not rows:
            rows = [["—", "—", "—", "—", "—", "—"]]
        t = Table([head, *rows])
        t.setStyle(self._table_style())
        return t

    def _seller_table(self, sellers):
        from reportlab.platypus import Table  # noqa: PLC0415
        head = ["Seller", "Platform", "Listings", "Avg price", "Vs. group avg %", "Rating"]
        rows = [[m.seller, m.platform, m.listing_count, m.average_price,
                 m.price_competitiveness_pct, m.seller_rating] for m in sellers[:20]]
        if not rows:
            rows = [["—", "—", "—", "—", "—", "—"]]
        t = Table([head, *rows])
        t.setStyle(self._table_style())
        return t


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
