import { get } from "./client";

export const ECOMMERCE_PLATFORMS = ["amazon", "flipkart", "alibaba", "walmart", "bestbuy", "samsung"];
export const SOCIAL_PLATFORMS = ["instagram", "youtube", "twitter"];

export function categoryOf(platform) {
  return SOCIAL_PLATFORMS.includes(platform) ? "Social Media" : "E-commerce";
}

export function listPlatforms() {
  return get("/platforms").then((r) => r.platforms);
}

export function getConfigSchema(platform) {
  return get(`/platforms/${platform}/config-schema`);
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
};

export function defaultMarketplace(platform) {
  return MARKETPLACE_OPTIONS[platform]?.[0] ?? "";
}
