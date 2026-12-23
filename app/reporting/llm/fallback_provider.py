"""Deterministic narrator used when no LLM is configured or a call fails.

It composes section narrative directly from the computed metrics, so a report is
always produced, every statement is metric-backed, and nothing is fabricated.
Output matches the same per-section response schema the LLM must return, and is
labelled ``source="deterministic_fallback"`` by the insight service.
"""

from __future__ import annotations

from app.reporting.constants import (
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
    SECTION_SELLER_COMPARISON,
    SECTION_SENTIMENT,
    SECTION_TOPIC,
    SECTION_WHITESPACE,
)
from app.reporting.schemas.report_summary import ReportSummary


def _evidence_ids(summary: ReportSummary, section: str, n: int = 2) -> list[str]:
    ids = [e.review_id for e in summary.evidence if e.section == section]
    return ids[:n]


def _point(title, observation, implication, metric_ids, evidence_ids=None) -> dict:
    return {
        "title": title,
        "observation": observation,
        "business_implication": implication,
        "supporting_metric_ids": metric_ids,
        "supporting_evidence_ids": evidence_ids or [],
    }


def build(section: str, summary: ReportSummary) -> dict:
    if section == SECTION_EXECUTIVE_SUMMARY:
        return _executive(summary)
    if section == SECTION_BRAND_COMPARISON:
        return _brand(summary)
    if section == SECTION_SENTIMENT:
        return _sentiment(summary)
    if section == SECTION_CATEGORY:
        return _category(summary)
    if section == SECTION_COMPLAINT:
        return _complaint(summary)
    if section == SECTION_RISK:
        return _risk(summary)
    if section == SECTION_RECOMMENDATIONS:
        return _recommendations(summary)
    if section == SECTION_TOPIC:
        return _topic(summary)
    if section == SECTION_ENGAGEMENT_KPIS:
        return _engagement(summary)
    if section == SECTION_CHANNEL_MIX:
        return _channel_mix(summary)
    if section == SECTION_INFLUENCER_VOICE:
        return _influencer(summary)
    if section == SECTION_PROMOTION:
        return _promotion(summary)
    if section == SECTION_AFTERSALES:
        return _aftersales(summary)
    if section == SECTION_WHITESPACE:
        return _whitespace(summary)
    if section == SECTION_OUTLOOK:
        return _outlook(summary)
    if section == SECTION_MEDIA_VOICE:
        return _media_voice(summary)
    if section == SECTION_PRICE_COMPARISON:
        return _price_comparison(summary)
    if section == SECTION_AVAILABILITY:
        return _availability(summary)
    if section == SECTION_SELLER_COMPARISON:
        return _seller_comparison(summary)
    return {"headline": "", "points": []}


def _executive(s: ReportSummary) -> dict:
    cov, sent = s.data_coverage, s.sentiment_summary
    points = [
        _point(
            "Overall customer sentiment",
            f"Across {cov.total_reviews} reviews on {cov.platforms} platform(s), "
            f"net sentiment is {sent.net_sentiment} ({sent.positive_pct}% positive, "
            f"{sent.negative_pct}% negative).",
            "Sets the baseline for every action below.",
            ["sentiment.net", "sentiment.positive_pct", "sentiment.negative_pct",
             "coverage.total_reviews"],
            _evidence_ids(s, SECTION_SENTIMENT),
        )
    ]
    if s.brand_metrics:
        top = max(s.brand_metrics, key=lambda b: b.net_sentiment)
        points.append(_point(
            "Sentiment leader",
            f"{top.brand} has the strongest net sentiment ({top.net_sentiment}) "
            f"on {top.mentions} mentions ({top.share_of_voice_pct}% share of voice).",
            "A benchmark the weaker brands trail.",
            [f"brand.{top.brand}.net_sentiment", f"brand.{top.brand}.share_of_voice_pct"],
            _evidence_ids(s, SECTION_BRAND_COMPARISON),
        ))
    if s.complaint_summary:
        c = s.complaint_summary[0]
        points.append(_point(
            "Top complaint driver",
            f"'{c.category}' is the leading complaint category "
            f"({c.count} complaints, {c.share_of_complaints_pct}% of all complaints).",
            "The largest single lever on negative sentiment.",
            [f"complaint.{c.category}.count", f"complaint.{c.category}.share_pct"],
            _evidence_ids(s, SECTION_COMPLAINT),
        ))
    escalate = [r for r in s.risk_summary if r.zone == "escalate"]
    if escalate:
        r = escalate[0]
        points.append(_point(
            "Risk signal",
            f"'{r.theme}' is in the escalate zone ({r.negative_share_pct}% negative, "
            f"QoQ growth {r.growth_qoq_pct}%).",
            "Needs a pre-emptive response before it grows.",
            [f"risk.{r.theme}.zone", f"risk.{r.theme}.negative_share_pct"],
        ))
    if s.monthly_trends.qoq_growth_pct is not None:
        points.append(_point(
            "Volume trend",
            f"Review volume moved {s.monthly_trends.qoq_growth_pct}% quarter-on-quarter.",
            "Indicates whether attention is rising or cooling.",
            ["trend.qoq_growth_pct"],
        ))
    return {"headline":
            f"Net sentiment {s.sentiment_summary.net_sentiment} across "
            f"{s.data_coverage.total_reviews} reviews.", "points": points}


def _brand(s: ReportSummary) -> dict:
    if not s.brand_metrics:
        return {"headline": "No brand-attributed reviews in scope.", "points": []}
    points = []
    sov = max(s.brand_metrics, key=lambda b: b.share_of_voice_pct)
    points.append(_point(
        "Share of voice",
        f"{sov.brand} leads share of voice at {sov.share_of_voice_pct}% "
        f"({sov.mentions} mentions).",
        "Most-discussed brand in scope.",
        [f"brand.{sov.brand}.share_of_voice_pct", f"brand.{sov.brand}.mentions"],
    ))
    lead = max(s.brand_metrics, key=lambda b: b.net_sentiment)
    lag = min(s.brand_metrics, key=lambda b: b.net_sentiment)
    points.append(_point(
        "Sentiment spread",
        f"{lead.brand} tops net sentiment ({lead.net_sentiment}); "
        f"{lag.brand} is lowest ({lag.net_sentiment}).",
        "Shows where advocacy and risk concentrate.",
        [f"brand.{lead.brand}.net_sentiment", f"brand.{lag.brand}.net_sentiment"],
        _evidence_ids(s, SECTION_BRAND_COMPARISON),
    ))
    for b in s.brand_metrics[:3]:
        if b.top_themes:
            t = b.top_themes[0]
            points.append(_point(
                f"{b.brand}: dominant theme",
                f"{b.brand}'s most-discussed theme is '{t['theme']}' "
                f"({t['mentions']} mentions, net {t['net_sentiment']}).",
                "Defines what this brand is known for.",
                [f"brand.{b.brand}.mentions"],
            ))
    return {"headline": f"{sov.brand} leads attention; {lead.brand} leads sentiment.",
            "points": points}


def _sentiment(s: ReportSummary) -> dict:
    sent = s.sentiment_summary
    points = [_point(
        "Sentiment split",
        f"{sent.positive_pct}% positive, {sent.neutral_pct}% neutral, "
        f"{sent.negative_pct}% negative (net {sent.net_sentiment}); "
        f"average rating {sent.average_rating}.",
        "The headline health metric.",
        ["sentiment.positive_pct", "sentiment.negative_pct", "sentiment.net",
         "sentiment.average_rating"],
    )]
    if s.platform_summary:
        best = max(s.platform_summary, key=lambda p: p.net_sentiment)
        worst = min(s.platform_summary, key=lambda p: p.net_sentiment)
        points.append(_point(
            "By platform",
            f"{best.platform} is most positive (net {best.net_sentiment}); "
            f"{worst.platform} least (net {worst.net_sentiment}).",
            "Guides where to steer high-value traffic.",
            [f"platform.{best.platform}.net_sentiment",
             f"platform.{worst.platform}.net_sentiment"],
        ))
    if s.monthly_trends.points:
        points.append(_point(
            "Trend",
            f"{len(s.monthly_trends.points)} months of data; "
            f"MoM volume growth {s.monthly_trends.mom_growth_pct}.",
            "Separates a one-off spike from a shift.",
            ["trend.mom_growth_pct", "trend.points"],
        ))
    return {"headline": f"Net sentiment {sent.net_sentiment}.", "points": points}


def _category(s: ReportSummary) -> dict:
    if not s.topic_summary:
        return {"headline": "No themes detected in scope.", "points": []}
    points = []
    for t in s.topic_summary[:5]:
        points.append(_point(
            f"Theme: {t.theme}",
            f"'{t.theme}' ({t.category}) has {t.mentions} mentions, net "
            f"{t.net_sentiment}, dominant sentiment {t.dominant_sentiment}.",
            "Positive cue to amplify." if t.net_sentiment >= 0 else "Negative driver to fix.",
            [f"topic.{t.theme}.mentions", f"topic.{t.theme}.net_sentiment"],
        ))
    return {"headline": f"{s.topic_summary[0].theme} is the most-discussed theme.",
            "points": points}


def _complaint(s: ReportSummary) -> dict:
    if not s.complaint_summary:
        return {"headline": "No complaints detected in scope.", "points": []}
    points = []
    for c in s.complaint_summary[:6]:
        points.append(_point(
            f"Complaint: {c.category}",
            f"'{c.category}' accounts for {c.count} complaints "
            f"({c.share_of_complaints_pct}% of all complaints).",
            "A concrete service/product fix target.",
            [f"complaint.{c.category}.count", f"complaint.{c.category}.share_pct"],
            _evidence_ids(s, SECTION_COMPLAINT),
        ))
    return {"headline": f"'{s.complaint_summary[0].category}' is the top complaint.",
            "points": points}


def _risk(s: ReportSummary) -> dict:
    flagged = [r for r in s.risk_summary if r.zone in ("escalate", "monitor")]
    if not flagged:
        return {"headline": "No theme meets the escalate rule this period.",
                "points": [_point(
                    "No active risk",
                    "No theme met volume + negative-share + QoQ-growth thresholds.",
                    "Continue routine monitoring.", ["risk.escalate_count"])]}
    points = []
    for r in flagged[:6]:
        points.append(_point(
            f"{r.zone.title()}: {r.theme}",
            f"'{r.theme}' — {r.negative_share_pct}% negative, QoQ growth "
            f"{r.growth_qoq_pct}, volume {r.volume}. {r.rationale}",
            "Act before it escalates." if r.zone == "monitor" else "Immediate attention.",
            [f"risk.{r.theme}.zone", f"risk.{r.theme}.negative_share_pct"],
        ))
    return {"headline": f"{len(flagged)} theme(s) need watching.", "points": points}


def _recommendations(s: ReportSummary) -> dict:
    recs = []
    for c in s.complaint_summary[:3]:
        recs.append({
            "area": "Customer Experience",
            "recommendation": f"Reduce '{c.category}' complaints through a targeted fix.",
            "priority": "P1" if c.share_of_complaints_pct >= 20 else "P2",
            "impact": "High" if c.share_of_complaints_pct >= 20 else "Medium",
            "effort": "Medium",
            "supporting_metric_ids": [f"complaint.{c.category}.count",
                                      f"complaint.{c.category}.share_pct"],
            "success_kpi": f"Lower share of '{c.category}' complaints next period",
        })
    for r in [r for r in s.risk_summary if r.zone == "escalate"][:2]:
        recs.append({
            "area": "Product / Quality",
            "recommendation": f"Pre-empt the rising '{r.theme}' issue.",
            "priority": "P1", "impact": "High", "effort": "Medium",
            "supporting_metric_ids": [f"risk.{r.theme}.zone",
                                      f"risk.{r.theme}.negative_share_pct"],
            "success_kpi": f"'{r.theme}' negative share falls below threshold",
        })
    if s.brand_metrics:
        lag = min(s.brand_metrics, key=lambda b: b.net_sentiment)
        recs.append({
            "area": "Marketing",
            "recommendation": f"Address {lag.brand}'s sentiment gap vs peers.",
            "priority": "P2", "impact": "Medium", "effort": "Low",
            "supporting_metric_ids": [f"brand.{lag.brand}.net_sentiment"],
            "success_kpi": f"{lag.brand} net sentiment improves next period",
        })
    if not recs:
        recs.append({
            "area": "Measurement",
            "recommendation": "Expand review coverage to strengthen future analysis.",
            "priority": "P3", "impact": "Low", "effort": "Low",
            "supporting_metric_ids": ["coverage.total_reviews"],
            "success_kpi": "More reviews collected next period",
        })
    return {"recommendations": recs}


def _topic(s: ReportSummary) -> dict:
    if not s.topic_summary:
        return {"headline": "No themes detected in scope.", "points": []}
    points = []
    for t in s.topic_summary[:6]:
        points.append(_point(
            f"Theme: {t.theme}",
            f"'{t.theme}' ({t.category}) accounts for {t.share_pct}% of themed "
            f"mentions ({t.mentions} total), net sentiment {t.net_sentiment}.",
            "A conversation driver worth amplifying." if t.net_sentiment >= 0
            else "A conversation driver worth addressing.",
            [f"topic.{t.theme}.mentions", f"topic.{t.theme}.share_pct"],
        ))
    return {"headline": f"'{s.topic_summary[0].theme}' leads themed conversation.",
            "points": points}


def _engagement(s: ReportSummary) -> dict:
    e = s.engagement_summary
    if not e.total_posts:
        return {"headline": "No social posts in scope.", "points": []}
    points = [_point(
        "Overall engagement",
        f"{e.total_posts} posts drew {e.total_likes} likes, {e.total_comments} "
        f"comments and {e.total_shares} shares ({e.average_engagement_per_post} "
        "average engagement per post).",
        "The baseline for how much attention the brand's content earns.",
        ["engagement.total_posts", "engagement.average_engagement_per_post"],
    )]
    if e.engagement_rate_pct is not None:
        points.append(_point(
            "Engagement rate",
            f"Engagement rate is {e.engagement_rate_pct}% of views.",
            "Indicates how compelling the content is to the audience it reaches.",
            ["engagement.engagement_rate_pct"],
        ))
    return {"headline": f"{e.total_posts} posts, {e.average_engagement_per_post} avg. engagement/post.",
            "points": points}


def _channel_mix(s: ReportSummary) -> dict:
    if not s.channel_summary:
        return {"headline": "No social channel data in scope.", "points": []}
    points = []
    lead = max(s.channel_summary, key=lambda c: c.share_of_posts_pct)
    points.append(_point(
        "Leading channel",
        f"{lead.platform} carries {lead.share_of_posts_pct}% of posts "
        f"({lead.posts} posts, net sentiment {lead.net_sentiment}).",
        "Where the social conversation is concentrated.",
        [f"channel.{lead.platform}.share_of_posts_pct", f"channel.{lead.platform}.net_sentiment"],
    ))
    for c in s.channel_summary[:3]:
        points.append(_point(
            f"{c.platform}: performance",
            f"{c.platform} has {c.posts} posts, {c.average_engagement_per_post} "
            f"average engagement per post, net sentiment {c.net_sentiment}.",
            "Channel-level performance to weigh content investment against.",
            [f"channel.{c.platform}.average_engagement_per_post"],
        ))
    return {"headline": f"{lead.platform} leads the social channel mix.", "points": points}


def _influencer(s: ReportSummary) -> dict:
    inf = s.influencer_summary
    if not inf.influencer_posts and not inf.verified_posts:
        return {"headline": "No influencer or verified-account activity in scope.", "points": []}
    points = [_point(
        "Influencer share",
        f"Influencers account for {inf.influencer_share_pct}% of posts "
        f"({inf.influencer_posts} posts); verified accounts for "
        f"{inf.verified_share_pct}% ({inf.verified_posts} posts).",
        "Shows how much of the conversation is earned vs. organic.",
        ["influencer.influencer_share_pct", "influencer.verified_share_pct"],
    )]
    if inf.by_tier:
        top = max(inf.by_tier, key=lambda t: t.posts)
        points.append(_point(
            f"Leading tier: {top.tier}",
            f"The {top.tier} tier posts most ({top.posts} posts, "
            f"{top.total_followers} combined followers, net sentiment {top.net_sentiment}).",
            "Identifies which tier of creator drives the most volume.",
            ["influencer.influencer_posts"],
        ))
    return {"headline": f"Influencers drive {inf.influencer_share_pct}% of posts.", "points": points}


def _promotion(s: ReportSummary) -> dict:
    if not s.promotion_summary:
        return {"headline": "No promotional products observed in scope.", "points": []}
    points = []
    for p in s.promotion_summary[:5]:
        disc = f"{p.average_discount_pct}% average discount" if p.average_discount_pct is not None else "an undisclosed discount"
        points.append(_point(
            f"Promotion: {p.promotion_type}",
            f"'{p.promotion_type}' covers {p.product_count} product(s) and "
            f"{p.review_count} review(s), with {disc} and net sentiment {p.net_sentiment}.",
            "Positive cue to extend." if p.net_sentiment >= 0 else "Sentiment risk to review before repeating.",
            [f"promotion.{p.promotion_type}.product_count", f"promotion.{p.promotion_type}.net_sentiment"],
        ))
    return {"headline": f"'{s.promotion_summary[0].promotion_type}' is the most-observed promotion type.",
            "points": points}


def _aftersales(s: ReportSummary) -> dict:
    if not s.aftersales_summary:
        return {"headline": "No after-sales (installation/repair/spares/warranty) mentions in scope.",
                "points": []}
    points = [_point(
        "Data basis",
        s.aftersales_summary[0].proxy_note,
        "Read these figures as a review-derived signal, not returns/RMA data.",
        [],
    )]
    for m in s.aftersales_summary[:4]:
        points.append(_point(
            f"{m.category.title()} experience",
            f"'{m.category}' has {m.mentions} mention(s), {m.negative_share_pct}% "
            f"negative, net sentiment {m.net_sentiment}.",
            "A concrete after-sales fix target." if m.negative_share_pct >= 50
            else "A generally adequate after-sales touchpoint.",
            [f"aftersales.{m.category}.mentions", f"aftersales.{m.category}.negative_share_pct"],
        ))
    return {"headline": f"'{s.aftersales_summary[0].category}' is the most-mentioned after-sales theme.",
            "points": points}


def _whitespace(s: ReportSummary) -> dict:
    if not s.whitespace_summary:
        return {"headline": "No competitive white space met the configured thresholds.", "points": []}
    points = []
    for g in sorted(s.whitespace_summary, key=lambda x: x.gap_score, reverse=True)[:5]:
        points.append(_point(
            f"Gap: {g.theme}",
            f"On '{g.theme}', {g.client_brand} nets {g.client_net_sentiment} vs. "
            f"competitors' {g.competitor_net_sentiment} (gap score {g.gap_score}). {g.rationale}",
            "An under-addressed theme competitors currently win on.",
            ["whitespace." + g.theme + ".gap_score"] if g.theme else [],
        ))
    top = max(s.whitespace_summary, key=lambda g: g.gap_score)
    return {"headline": f"'{top.theme}' is the largest competitive gap for {top.client_brand}.",
            "points": points}


def _outlook(s: ReportSummary) -> dict:
    pts = s.outlook_summary.points
    if not pts:
        return {"headline": "Insufficient trend history to project an outlook.", "points": []}
    points = [_point(
        "Projection basis",
        s.outlook_summary.caveat,
        "Treat the figures below as directional, not a statistical forecast.",
        [],
    )]
    for p in pts:
        if p.method == "insufficient_data":
            continue
        points.append(_point(
            f"{p.dimension.replace('_', ' ').title()} outlook",
            f"Projected {p.dimension} is {p.projected_value} ({p.zone} zone, "
            f"trailing delta {p.trailing_delta_pct}%). {p.note}",
            "Early warning to act on before the next period lands." if p.zone in ("monitor", "escalate")
            else "No action indicated beyond routine monitoring.",
            [f"outlook.{p.dimension}.projected_value"],
        ))
    return {"headline": "Next-quarter outlook computed from recent trailing periods.", "points": points}


def _media_voice(s: ReportSummary) -> dict:
    m = s.media_summary
    if not m.total_mentions:
        return {"headline": "No Google News mentions found in scope.", "points": []}
    points = [_point(
        "Coverage volume & tone",
        f"{m.total_mentions} news mention(s), net sentiment {m.net_sentiment} "
        f"({m.positive_pct}% positive, {m.negative_pct}% negative).",
        "The press narrative customers and investors also see.",
        ["media.total_mentions", "media.net_sentiment"],
    )]
    if m.top_keyword:
        points.append(_point(
            "Leading keyword",
            f"'{m.top_keyword}' appears in {m.top_keyword_mentions} mention(s).",
            "What the press currently associates most with the brand.",
            ["media.top_keyword_mentions"],
        ))
    if m.by_source:
        top = max(m.by_source, key=lambda src: src.mentions)
        points.append(_point(
            f"Leading outlet: {top.source_name}",
            f"{top.source_name} carries {top.share_of_mentions_pct}% of coverage "
            f"(net sentiment {top.net_sentiment}).",
            "The single most influential outlet to track or engage.",
            [f"media.{top.source_name}.share_of_mentions_pct"] if top.source_name else [],
        ))
    return {"headline": f"{m.total_mentions} mentions, net sentiment {m.net_sentiment}.", "points": points}


def _price_comparison(s: ReportSummary) -> dict:
    if not s.pricing_summary:
        return {"headline": "No matched product listings in scope.", "points": []}
    spreads = [m for m in s.pricing_summary if m.price_spread_pct is not None]
    points = []
    if spreads:
        widest = max(spreads, key=lambda m: m.price_spread_pct)
        points.append(_point(
            "Widest price spread",
            f"{widest.product_name or widest.group_key} varies {widest.price_spread_pct}% "
            f"between platforms (cheapest on {widest.cheapest_platform}).",
            "The clearest price-arbitrage or undercutting signal in scope.",
            ["pricing." + widest.group_key + ".price_spread_pct"],
        ))
    multi = [m for m in s.pricing_summary if m.listing_count > 1]
    points.append(_point(
        "Listing coverage",
        f"{len(multi)} of {len(s.pricing_summary)} compared products have more "
        "than one matched listing, enabling a real cross-platform comparison.",
        "Products with only one listing cannot show a price spread.",
        [],
    ))
    return {"headline": f"{len(s.pricing_summary)} product(s) compared across platforms.",
            "points": points}


def _availability(s: ReportSummary) -> dict:
    if not s.availability_summary:
        return {"headline": "No availability data in scope.", "points": []}
    points = []
    worst = min(s.availability_summary, key=lambda m: m.in_stock_pct)
    points.append(_point(
        "Lowest in-stock rate",
        f"{worst.platform} has the lowest in-stock rate at {worst.in_stock_pct}% "
        f"({worst.out_of_stock} out of stock, {worst.partially_available} partial).",
        "A fulfillment risk that can cost sales if left unaddressed.",
        [f"availability.{worst.platform}.in_stock_pct"],
    ))
    best = max(s.availability_summary, key=lambda m: m.in_stock_pct)
    if best.platform != worst.platform:
        points.append(_point(
            "Highest in-stock rate",
            f"{best.platform} leads availability at {best.in_stock_pct}% in stock.",
            "The platform best positioned to capture demand right now.",
            [f"availability.{best.platform}.in_stock_pct"],
        ))
    return {"headline": f"Availability ranges {worst.in_stock_pct}%-{best.in_stock_pct}% across platforms.",
            "points": points}


def _seller_comparison(s: ReportSummary) -> dict:
    if not s.seller_summary:
        return {"headline": "No seller data in scope.", "points": []}
    priced = [m for m in s.seller_summary if m.price_competitiveness_pct is not None]
    points = []
    if priced:
        cheapest = min(priced, key=lambda m: m.price_competitiveness_pct)
        points.append(_point(
            "Most price-competitive seller",
            f"{cheapest.seller} on {cheapest.platform} prices "
            f"{cheapest.price_competitiveness_pct}% vs. the group average.",
            "The seller most likely to win price-sensitive buyers.",
            [f"seller.{cheapest.seller}.price_competitiveness_pct"],
        ))
    rated = [m for m in s.seller_summary if m.seller_rating is not None]
    if rated:
        top_rated = max(rated, key=lambda m: m.seller_rating)
        points.append(_point(
            "Highest-rated seller",
            f"{top_rated.seller} on {top_rated.platform} has the highest seller "
            f"rating ({top_rated.seller_rating}).",
            "A trust signal that can offset a higher price.",
            [],
        ))
    return {"headline": f"{len(s.seller_summary)} seller(s) compared within scope.", "points": points}
