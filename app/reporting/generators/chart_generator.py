"""Matplotlib charts rendered to PNG bytes for embedding in the PDF.

Matplotlib is imported lazily; if it is not installed, every method returns
``None`` and the PDF simply omits charts (text/tables still render).
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

from app.core.logging import get_logger
from app.reporting.constants import BRAND_SERIES_COLORS, PALETTE, SENTIMENT_COLORS

_log = get_logger("reporting.charts")

_FONT_DIR = Path(__file__).resolve().parent.parent / "assets" / "fonts"
_CHART_FONT = "Carlito"


def _plt():
    import logging  # noqa: PLC0415

    import matplotlib  # noqa: PLC0415
    matplotlib.use("Agg")
    logging.getLogger("matplotlib").setLevel(logging.WARNING)
    import matplotlib.font_manager as fm  # noqa: PLC0415
    import matplotlib.pyplot as plt  # noqa: PLC0415

    font_family = "sans-serif"
    for ttf in ("Carlito-Regular.ttf", "Carlito-Bold.ttf"):
        path = _FONT_DIR / ttf
        if path.exists():
            fm.fontManager.addfont(str(path))
            font_family = _CHART_FONT

    ink = PALETTE["ink"]
    plt.rcParams.update({
        "font.family": font_family,
        "text.color": ink,
        "axes.edgecolor": PALETTE["border"],
        "axes.labelcolor": ink,
        "axes.titlecolor": ink,
        "axes.titlelocation": "left",
        "axes.titleweight": "bold",
        "axes.spines.top": False,
        "axes.spines.right": False,
        "axes.grid": True,
        "axes.grid.axis": "y",
        "axes.axisbelow": True,
        "grid.color": PALETTE["surface"],
        "grid.linewidth": 0.8,
        "xtick.color": PALETTE["ink_muted"],
        "ytick.color": PALETTE["ink_muted"],
        "legend.frameon": False,
    })
    return plt


class ChartGenerator:
    def __init__(self) -> None:
        try:
            self._plt = _plt()
            self.available = True
        except Exception as exc:  # pragma: no cover
            _log.warning("event=matplotlib_unavailable error=%s", exc)
            self._plt = None
            self.available = False

    def _render(self, fig) -> bytes:
        buf = io.BytesIO()
        fig.savefig(buf, format="png", dpi=130, bbox_inches="tight")
        self._plt.close(fig)
        return buf.getvalue()

    # ── individual charts ───────────────────────────────────────────────────

    def sentiment_donut(self, sentiment: dict[str, Any]) -> bytes | None:
        if not self.available:
            return None
        labels, sizes, colors = [], [], []
        for key in ("positive", "neutral", "negative", "mixed"):
            val = sentiment.get(key, 0)
            if val:
                labels.append(f"{key.title()} ({val})")
                sizes.append(val)
                colors.append(SENTIMENT_COLORS.get(key, PALETTE["neutral"]))
        if not sizes:
            return None
        fig, ax = self._plt.subplots(figsize=(5.4, 3.2))
        wedges, _ = ax.pie(sizes, colors=colors, startangle=90, wedgeprops=dict(width=0.42))
        ax.legend(wedges, labels, loc="center left", bbox_to_anchor=(1.0, 0.5),
                  fontsize=8, frameon=False)
        ax.set_title("Sentiment split", fontsize=10)
        return self._render(fig)

    def share_of_voice(self, brands: list[dict]) -> bytes | None:
        if not self.available or not brands:
            return None
        brands = brands[:7]
        labels = [f"{b['brand']} ({b['share_of_voice_pct']}%)" for b in brands]
        sizes = [b["mentions"] for b in brands]
        colors = BRAND_SERIES_COLORS[:len(brands)]
        fig, ax = self._plt.subplots(figsize=(5.6, 3.2))
        wedges, _ = ax.pie(sizes, colors=colors, startangle=90, wedgeprops=dict(width=0.42))
        ax.legend(wedges, labels, loc="center left", bbox_to_anchor=(1.0, 0.5),
                  fontsize=7, frameon=False)
        ax.set_title("Share of voice", fontsize=10)
        return self._render(fig)

    def brand_net_sentiment(self, brands: list[dict]) -> bytes | None:
        if not self.available or not brands:
            return None
        brands = sorted(brands, key=lambda b: b["net_sentiment"])[:10]
        names = [b["brand"] for b in brands]
        vals = [b["net_sentiment"] for b in brands]
        colors = [PALETTE["blue"] if v >= 0 else PALETTE["coral"] for v in vals]
        fig, ax = self._plt.subplots(figsize=(5.2, 3.2))
        ax.barh(names, vals, color=colors)
        ax.axvline(0, color=PALETTE["ink"], linewidth=0.6)
        ax.set_title("Net sentiment by brand", fontsize=10)
        ax.tick_params(labelsize=8)
        return self._render(fig)

    def monthly_trend(self, points: list[dict]) -> bytes | None:
        if not self.available or len(points) < 2:
            return None
        periods = [p["period"] for p in points]
        reviews = [p["reviews"] for p in points]
        net = [p["net_sentiment"] for p in points]
        fig, ax1 = self._plt.subplots(figsize=(5.6, 3.0))
        ax1.plot(periods, reviews, color=PALETTE["blue"], marker="o", label="Reviews")
        ax1.set_ylabel("Reviews", fontsize=8, color=PALETTE["blue"])
        ax2 = ax1.twinx()
        ax2.plot(periods, net, color=PALETTE["coral"], marker="s", label="Net sentiment")
        ax2.set_ylabel("Net sentiment", fontsize=8, color=PALETTE["coral"])
        ax1.set_title("Monthly volume & sentiment", fontsize=10)
        ax1.tick_params(axis="x", labelrotation=45, labelsize=7)
        ax1.tick_params(axis="y", labelsize=8)
        return self._render(fig)

    def complaint_bar(self, complaints: list[dict]) -> bytes | None:
        if not self.available or not complaints:
            return None
        complaints = complaints[:8]
        names = [c["category"] for c in complaints][::-1]
        vals = [c["count"] for c in complaints][::-1]
        fig, ax = self._plt.subplots(figsize=(5.2, 3.0))
        ax.barh(names, vals, color=PALETTE["coral"])
        ax.set_title("Complaints by category", fontsize=10)
        ax.tick_params(labelsize=8)
        return self._render(fig)

    def topic_bar(self, topics: list[dict]) -> bytes | None:
        if not self.available or not topics:
            return None
        topics = topics[:10]
        names = [t["theme"] for t in topics][::-1]
        vals = [t["net_sentiment"] for t in topics][::-1]
        colors = [PALETTE["blue"] if v >= 0 else PALETTE["coral"] for v in vals]
        fig, ax = self._plt.subplots(figsize=(5.2, 3.2))
        ax.barh(names, vals, color=colors)
        ax.axvline(0, color=PALETTE["ink"], linewidth=0.6)
        ax.set_title("Theme net sentiment", fontsize=10)
        ax.tick_params(labelsize=8)
        return self._render(fig)

    def theme_bubbles(self, topics: list[dict]) -> bytes | None:
        """Bubble cloud sized by mentions, colored by dominant sentiment.
        Approximates (not identical to) the reference report's hand-packed
        circle-cluster look via a simple spiral layout, not true circle
        packing."""
        if not self.available or not topics:
            return None
        topics = sorted(topics, key=lambda t: t["mentions"], reverse=True)[:7]
        max_mentions = max(t["mentions"] for t in topics) or 1
        fig, ax = self._plt.subplots(figsize=(5.2, 3.4))
        positions = [(0, 0), (-1.3, 0.9), (1.3, 0.9), (-1.3, -0.9), (1.3, -0.9),
                     (-2.4, 0), (2.4, 0)]
        for (x, y), t in zip(positions, topics):
            size = 1800 + 7200 * (t["mentions"] / max_mentions)
            color = SENTIMENT_COLORS.get(t.get("dominant_sentiment", "neutral"), PALETTE["neutral"])
            ax.scatter([x], [y], s=size, color=color, alpha=0.9, edgecolors=PALETTE["white"], linewidths=1.5)
            ax.annotate(t["theme"], (x, y), ha="center", va="center", fontsize=7.5,
                       color=PALETTE["white"] if color != PALETTE["neutral"] else PALETTE["ink"],
                       wrap=True)
        ax.set_xlim(-3.4, 3.4)
        ax.set_ylim(-2.0, 2.0)
        ax.axis("off")
        ax.set_title("Top themes by volume", fontsize=10, loc="left")
        return self._render(fig)

    def risk_quadrant(self, risk_items: list[dict]) -> bytes | None:
        """Growth vs negativity scatter with MONITOR/WATCH/ESCALATE zones,
        bubble size = volume -- the reference report's risk-watch chart."""
        if not self.available or not risk_items:
            return None
        items = [r for r in risk_items if r.get("growth_qoq_pct") is not None][:8]
        if not items:
            return None
        zone_color = {"escalate": PALETTE["coral"], "monitor": PALETTE["orange"], "watch": PALETTE["blue"]}
        fig, ax = self._plt.subplots(figsize=(5.2, 3.4))
        max_volume = max(r["volume"] for r in items) or 1
        for r in items:
            size = 200 + 1400 * (r["volume"] / max_volume)
            color = zone_color.get(r.get("zone", "watch"), PALETTE["neutral"])
            ax.scatter(r["growth_qoq_pct"], r["negative_share_pct"], s=size, color=color, alpha=0.85)
            ax.annotate(r["theme"], (r["growth_qoq_pct"], r["negative_share_pct"]),
                       fontsize=7, xytext=(5, 5), textcoords="offset points", color=PALETTE["ink"])
        ax.axvline(20, color=PALETTE["ink_muted"], linewidth=0.7, linestyle="--")
        ax.axhline(55, color=PALETTE["ink_muted"], linewidth=0.7, linestyle="--")
        ax.set_xlabel("Volume growth QoQ (%)", fontsize=8)
        ax.set_ylabel("Negative share (%)", fontsize=8)
        ax.set_title("Risk map: growth vs negativity", fontsize=10, loc="left")
        ax.tick_params(labelsize=8)
        return self._render(fig)

    def build_all(self, summary) -> dict[str, bytes]:
        """Render the standard chart set; skips any that have no data."""
        out: dict[str, bytes] = {}
        def put(name, data):
            if data:
                out[name] = data
        put("sentiment_donut", self.sentiment_donut(summary.sentiment_summary.model_dump()))
        put("share_of_voice", self.share_of_voice([b.model_dump() for b in summary.brand_metrics]))
        put("brand_net_sentiment", self.brand_net_sentiment([b.model_dump() for b in summary.brand_metrics]))
        put("monthly_trend", self.monthly_trend([p.model_dump() for p in summary.monthly_trends.points]))
        put("complaint_bar", self.complaint_bar([c.model_dump() for c in summary.complaint_summary]))
        put("topic_bar", self.topic_bar([t.model_dump() for t in summary.topic_summary]))
        put("theme_bubbles", self.theme_bubbles([t.model_dump() for t in summary.topic_summary]))
        put("risk_quadrant", self.risk_quadrant([r.model_dump() for r in summary.risk_summary]))
        return out
