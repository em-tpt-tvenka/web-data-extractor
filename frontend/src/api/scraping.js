import { post } from "./client";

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
  category,
  competitors,
  keywords,
  marketplace,
  language,
  minPrice,
  maxPrice,
  excludeKeywords,
  maxProducts,
  maxPages,
  dateRange,
  formats,
  platformOptions,
}) {
  const body = {
    platform,
    search: {
      product: product || undefined,
      brand: brand || undefined,
      category: category || undefined,
      competitors: competitors || [],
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
      max_products: maxProducts === null || maxProducts === undefined || maxProducts === "" ? 20 : maxProducts,
      max_pages: maxPages ?? 1,
      date_range: dateRange || { type: "last_1_year" },
    },
    output_options: { formats: formats?.length ? formats : ["json"] },
    platform_options: platformOptions && Object.keys(platformOptions).length
      ? { [platform]: platformOptions }
      : {},
    // Also write to MongoDB (in addition to the file export above) so this
    // job's records show up in Data Explorer. The service default is
    // files-only; a Mongo write failure here falls back to file-only and
    // doesn't fail the job (see app/orchestrator/engine.py).
    storage: { mongodb: true },
  };
  return post("/scraping/jobs", body);
}
