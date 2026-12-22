"""Next-period outlook: a trailing average of recent period-over-period
deltas in ``monthly_trends`` (TrendSummary). Explicitly **not** a
statistical forecast or regression -- no numpy/scipy dependency, just a
mean of the last few deltas with an "indicative only" caveat baked into
``OutlookSummary.caveat``. metric_index prefix ``outlook.*``."""

from __future__ import annotations

from app.reporting.schemas.report_metrics import OutlookPoint, OutlookSummary, TrendSummary


def _next_month_label(period: str) -> str | None:
    try:
        year, month = (int(p) for p in period.split("-"))
    except (ValueError, AttributeError):
        return None
    year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return f"{year:04d}-{month:02d}"


def _trailing_deltas(values: list[float], window: int) -> list[float]:
    recent = values[-(window + 1):]
    return [recent[i] - recent[i - 1] for i in range(1, len(recent))]


def _zone(delta_pct: float | None, *, watch: float, monitor: float, escalate: float) -> str:
    """Thresholds are negative drop-percentages (e.g. -5.0); a delta more
    negative than a threshold escalates. Positive/flat deltas stay 'stable'."""
    if delta_pct is None:
        return "stable"
    if delta_pct <= escalate:
        return "escalate"
    if delta_pct <= monitor:
        return "monitor"
    if delta_pct <= watch:
        return "watch"
    return "stable"


def _project(
    dimension: str, values: list[float], period_label: str | None, *,
    min_points: int, window: int, watch: float, monitor: float, escalate: float,
) -> OutlookPoint:
    if len(values) < min_points:
        return OutlookPoint(
            dimension=dimension, method="insufficient_data",
            note=f"Fewer than {min_points} data points available; no projection computed.",
        )

    deltas = _trailing_deltas(values, window)
    avg_delta = sum(deltas) / len(deltas) if deltas else 0.0
    last = values[-1]
    projected = round(last + avg_delta, 2)
    delta_pct = round((avg_delta / last) * 100.0, 2) if last else None

    return OutlookPoint(
        dimension=dimension,
        period=period_label,
        projected_value=projected,
        trailing_delta_pct=delta_pct,
        method="trailing_average",
        zone=_zone(delta_pct, watch=watch, monitor=monitor, escalate=escalate),
        note=f"Trailing average of the last {len(deltas)} period-over-period change(s).",
    )


def outlook_summary(
    trend: TrendSummary,
    *,
    min_points: int = 3,
    window: int = 3,
    watch_drop_pct: float = -5.0,
    monitor_drop_pct: float = -10.0,
    escalate_drop_pct: float = -20.0,
) -> tuple[OutlookSummary, dict]:
    points = trend.points
    next_period = _next_month_label(points[-1].period) if points else None

    review_counts = [float(p.reviews) for p in points]
    sentiments = [float(p.net_sentiment) for p in points]

    outlook_points = [
        _project(
            "reviews", review_counts, next_period,
            min_points=min_points, window=window,
            watch=watch_drop_pct, monitor=monitor_drop_pct, escalate=escalate_drop_pct,
        ),
        _project(
            "net_sentiment", sentiments, next_period,
            min_points=min_points, window=window,
            watch=watch_drop_pct, monitor=monitor_drop_pct, escalate=escalate_drop_pct,
        ),
    ]
    summary = OutlookSummary(points=outlook_points)

    index: dict = {}
    for p in outlook_points:
        index[f"outlook.{p.dimension}.method"] = p.method
        if p.projected_value is not None:
            index[f"outlook.{p.dimension}.projected_value"] = p.projected_value
        if p.trailing_delta_pct is not None:
            index[f"outlook.{p.dimension}.trailing_delta_pct"] = p.trailing_delta_pct
        index[f"outlook.{p.dimension}.zone"] = p.zone
    return summary, index
