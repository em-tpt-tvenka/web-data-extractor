import { post } from "./client";

const DATE_RANGE_TYPES = ["last_1_year", "last_2_years", "monthly", "quarterly"];
export { DATE_RANGE_TYPES };

/**
 * One generic job-creation path for every platform (e-commerce and social
 * alike): POST /scraping/jobs accepts the full Platform enum, so this avoids
 * /social/jobs' IMPLEMENTED_SOCIAL_PLATFORMS restriction (only "instagram"
 * today) and keeps New Extraction's behavior consistent across all 9
 * platforms.
 */
export function createScrapeJob({
  platform,
  product,
  brand,
  keywords,
  marketplace,
  language,
  minPrice,
  maxPrice,
  excludeKeywords,
  maxProducts,
  maxPages,
  dateRangeType,
  formats,
  platformOptions,
}) {
  const body = {
    platform,
    search: {
      product,
      brand: brand || undefined,
      keywords: keywords || [],
      marketplace: marketplace || "",
      language: language || undefined,
    },
    filters: {
      min_price: minPrice || undefined,
      max_price: maxPrice || undefined,
      exclude_keywords: excludeKeywords || [],
    },
    scraping_options: {
      max_products: maxProducts || 20,
      max_pages: maxPages ?? 1,
      date_range: { type: dateRangeType || "last_1_year" },
    },
    output_options: { formats: formats?.length ? formats : ["json"] },
    platform_options: platformOptions && Object.keys(platformOptions).length
      ? { [platform]: platformOptions }
      : {},
  };
  return post("/scraping/jobs", body);
}
