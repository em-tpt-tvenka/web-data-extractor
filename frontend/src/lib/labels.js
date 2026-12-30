// Display names shared by every page, so a raw backend value such as
// "google_news" or "RESPONSE_TIME_ANOMALY" is never shown as-is.

const PLATFORM_LABELS = {
  bestbuy: "Best Buy",
  google_news: "Google News",
  twitter: "X (Twitter)",
  youtube: "YouTube",
};

/** "competitive_analysis" / "JOB_LEVEL_FAILURE" -> "Competitive Analysis" */
export function humanize(value) {
  const s = String(value ?? "").replaceAll("_", " ");
  const lowered = s === s.toUpperCase() ? s.toLowerCase() : s;
  return lowered.replace(/\b\w/g, (c) => c.toUpperCase());
}

export function platformLabel(platform) {
  if (!platform) return "—";
  return PLATFORM_LABELS[platform] || humanize(platform);
}
