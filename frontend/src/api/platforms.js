import { get } from "./client";

export const ECOMMERCE_PLATFORMS = ["amazon", "flipkart", "alibaba", "walmart", "bestbuy", "samsung"];
export const SOCIAL_PLATFORMS = ["instagram", "youtube", "twitter"];
export const NEWS_PLATFORMS = ["google_news"];

export function categoryOf(platform) {
  if (NEWS_PLATFORMS.includes(platform)) return "News & Media";
  return SOCIAL_PLATFORMS.includes(platform) ? "Social Media" : "E-commerce";
}

export function listPlatforms() {
  return get("/platforms").then((r) => r.platforms);
}

// Config schemas only change when the backend is redeployed, so each one is
// requested once per page load and shared by the pages that need it. A failed
// request is not kept, so the next call tries again.
const schemaCache = new Map();

export function getConfigSchema(platform) {
  if (!schemaCache.has(platform)) {
    const request = get(`/platforms/${encodeURIComponent(platform)}/config-schema`);
    request.catch(() => schemaCache.delete(platform));
    schemaCache.set(platform, request);
  }
  return schemaCache.get(platform);
}

// Accepted search.marketplace values per platform (Amazon's list is enforced
// server-side per README; the rest are each platform's single storefront
// domain, taken from app/schemas/scraping.py's own request examples).
export const MARKETPLACE_OPTIONS = {
  amazon: ["amazon.in", "amazon.com", "amazon.co.uk", "amazon.ca", "amazon.com.au"],
  flipkart: ["flipkart.com"],
  alibaba: ["alibaba.com"],
  walmart: ["walmart.com"],
  bestbuy: ["bestbuy.com"],
  samsung: ["samsung.com"],
  instagram: ["instagram.com"],
  youtube: ["youtube.com"],
  twitter: ["x.com"],
  google_news: ["news.google.com"],
};

export function listNewsProviders() {
  return get("/platforms/google_news/providers");
}

export function defaultMarketplace(platform) {
  return MARKETPLACE_OPTIONS[platform]?.[0] ?? "";
}
