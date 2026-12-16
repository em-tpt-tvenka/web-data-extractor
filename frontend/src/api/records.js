import { get } from "./client";

/** Browse real scraped records from MongoDB's `records` collection. Only
 * records from jobs that wrote to Mongo appear here -- see createScrapeJob's
 * storage.mongodb flag. */
export function listRecords({ platform, q, limit = 50, skip = 0 } = {}) {
  const params = new URLSearchParams();
  if (platform && platform !== "all") params.set("platform", platform);
  if (q) params.set("q", q);
  params.set("limit", limit);
  params.set("skip", skip);
  return get(`/records?${params.toString()}`);
}

/** Total record count + a per-day new-record count for the last `days` days,
 * for Overview's "Collection activity" chart and "Products collected" stat. */
export function getRecordStats(days = 7) {
  return get(`/records/stats?days=${days}`);
}
