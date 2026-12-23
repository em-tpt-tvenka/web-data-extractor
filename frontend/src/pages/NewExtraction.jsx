import { useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import PageHeader from "../components/PageHeader.jsx";
import Card from "../components/Card.jsx";
import Button from "../components/Button.jsx";
import FormField from "../components/FormField.jsx";
import LoadingSpinner from "../components/LoadingSpinner.jsx";
import {
  listPlatforms,
  getConfigSchema,
  categoryOf,
  MARKETPLACE_OPTIONS,
  defaultMarketplace,
  ECOMMERCE_PLATFORMS,
  SOCIAL_PLATFORMS,
  NEWS_PLATFORMS,
  listNewsProviders,
} from "../api/platforms.js";
import { createScrapeJob } from "../api/scraping.js";
import { createNewsConfig } from "../api/newsConfigs.js";
import { DATE_RANGE_GROUPS, resolveDateRange } from "../lib/dateRange.js";

const CATEGORIES = ["E-commerce", "Social Media", "News & Media"];
const CATEGORY_PLATFORMS = {
  "E-commerce": ECOMMERCE_PLATFORMS,
  "Social Media": SOCIAL_PLATFORMS,
  "News & Media": NEWS_PLATFORMS,
};

function todayISO() {
  return new Date().toISOString().slice(0, 10);
}

export default function NewExtraction() {
  const navigate = useNavigate();
  const [category, setCategory] = useState("E-commerce");
  const [allPlatforms, setAllPlatforms] = useState([]);
  const [platform, setPlatform] = useState("");
  const [schema, setSchema] = useState(null);
  const [schemaLoading, setSchemaLoading] = useState(false);
  const [schemaError, setSchemaError] = useState(null);

  const [product, setProduct] = useState("");
  const [brand, setBrand] = useState("");
  const [keywordsText, setKeywordsText] = useState("");
  const [marketplace, setMarketplace] = useState("");
  const [maxProducts, setMaxProducts] = useState(20);
  const [maxPages, setMaxPages] = useState(1);
  const [dateRangeSelection, setDateRangeSelection] = useState("last_1_year");
  const [customStart, setCustomStart] = useState("");
  const [customEnd, setCustomEnd] = useState(todayISO());
  const [formats, setFormats] = useState(["json", "excel"]);
  const [platformValues, setPlatformValues] = useState({});

  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState(null);
  const [submitted, setSubmitted] = useState(null);

  useEffect(() => {
    listPlatforms().then(setAllPlatforms).catch(() => setAllPlatforms([]));
  }, []);

  const platformsInCategory = useMemo(() => {
    const known = CATEGORY_PLATFORMS[category] || [];
    return allPlatforms.filter((p) => known.includes(p) && categoryOf(p) === category);
  }, [allPlatforms, category]);

  const isNews = platform === "google_news";
  const [productCategory, setProductCategory] = useState(""); // search.category (product category/industry)
  const [competitorsText, setCompetitorsText] = useState("");
  const [newsFrequency, setNewsFrequency] = useState("once");
  const [newsProviders, setNewsProviders] = useState([]);
  const [configSubmitted, setConfigSubmitted] = useState(null);

  useEffect(() => {
    if (isNews) {
      listNewsProviders().then(setNewsProviders).catch(() => setNewsProviders([]));
    }
  }, [isNews]);

  useEffect(() => {
    if (platformsInCategory.length && !platformsInCategory.includes(platform)) {
      setPlatform(platformsInCategory[0]);
    }
  }, [platformsInCategory]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!platform) return;
    setMarketplace(defaultMarketplace(platform));
    setSchema(null);
    setSchemaError(null);
    setSchemaLoading(true);
    getConfigSchema(platform)
      .then((s) => {
        setSchema(s);
        const defaults = {};
        for (const f of s.fields) defaults[f.name] = f.default;
        setPlatformValues(defaults);
      })
      .catch((err) => setSchemaError(err.message))
      .finally(() => setSchemaLoading(false));
  }, [platform]);

  async function handleSubmit(e) {
    e.preventDefault();
    setSubmitError(null);
    setSubmitting(true);
    const keywords = keywordsText.split(",").map((s) => s.trim()).filter(Boolean);
    const competitors = competitorsText.split(",").map((s) => s.trim()).filter(Boolean);
    try {
      if (isNews && newsFrequency !== "once") {
        // Recurring: save a Scheduled News Monitoring config instead of a
        // one-off job -- Celery beat dispatches a normal google_news job
        // for it whenever it's due (see app.platforms.google_news.scheduler).
        const result = await createNewsConfig({
          name: [brand, product, productCategory].filter(Boolean).join(" ") || "News monitor",
          search: {
            product: product || undefined,
            brand: brand || undefined,
            category: productCategory || undefined,
            competitors,
            keywords,
            marketplace: marketplace || "news.google.com",
            language: undefined,
          },
          options: platformValues,
          frequency: newsFrequency,
        });
        setConfigSubmitted(result);
        setSubmitted(null);
      } else {
        const result = await createScrapeJob({
          platform,
          product,
          brand,
          category: isNews ? productCategory : undefined,
          competitors: isNews ? competitors : undefined,
          keywords,
          marketplace,
          maxProducts: maxProducts === null || maxProducts === "" ? 20 : Number(maxProducts),
          maxPages: Number(maxPages),
          dateRange: resolveDateRange(dateRangeSelection, customStart, customEnd),
          formats,
          platformOptions: platformValues,
        });
        setSubmitted(result);
        setConfigSubmitted(null);
      }
    } catch (err) {
      setSubmitError(err.message);
    } finally {
      setSubmitting(false);
    }
  }

  function toggleFormat(fmt) {
    setFormats((prev) => (prev.includes(fmt) ? prev.filter((f) => f !== fmt) : [...prev, fmt]));
  }

  return (
    <div>
      <PageHeader title="New Extraction" breadcrumb="Workspace / New Extraction" />

      {submitted && (
        <Card className="mb-4 border-emerald-200">
          <p className="text-sm text-plum">
            Extraction job <span className="font-mono font-semibold">{submitted.job_id}</span> started
            for <span className="font-semibold">{submitted.platform}</span>.
          </p>
          <div className="mt-2.5 flex gap-2.5">
            <Button onClick={() => navigate("/jobs")}>Go to Jobs Monitor</Button>
            <Button variant="secondary" onClick={() => setSubmitted(null)}>
              Start another
            </Button>
          </div>
        </Card>
      )}

      {configSubmitted && (
        <Card className="mb-4 border-emerald-200">
          <p className="text-sm text-plum">
            Scheduled news monitor <span className="font-mono font-semibold">{configSubmitted.config_id}</span>{" "}
            created (<span className="font-semibold">{configSubmitted.frequency}</span>). Its first job runs
            automatically at the next scheduler pass.
          </p>
          <div className="mt-2.5 flex gap-2.5">
            <Button onClick={() => navigate("/jobs")}>Go to Jobs Monitor</Button>
            <Button variant="secondary" onClick={() => setConfigSubmitted(null)}>
              Start another
            </Button>
          </div>
        </Card>
      )}

      <form onSubmit={handleSubmit}>
        <Card title="Platform" subtitle="Choose where to collect data from" className="mb-4">
          <div className="flex gap-2 mb-3">
            {CATEGORIES.map((c) => (
              <button
                type="button"
                key={c}
                onClick={() => setCategory(c)}
                className={`px-3.5 py-1.5 rounded-lg text-sm font-semibold ${
                  category === c ? "bg-violet text-white" : "bg-lavender/40 text-plum/70"
                }`}
              >
                {c}
              </button>
            ))}
          </div>
          <div className="flex flex-wrap gap-2">
            {platformsInCategory.length === 0 && (
              <p className="text-sm text-plum/50">Loading platforms…</p>
            )}
            {platformsInCategory.map((p) => (
              <button
                type="button"
                key={p}
                onClick={() => setPlatform(p)}
                className={`px-3.5 py-1.5 rounded-lg text-sm font-medium capitalize border ${
                  platform === p
                    ? "bg-plum text-white border-plum"
                    : "bg-ivory text-plum border-violet/20 hover:border-violet/50"
                }`}
              >
                {p}
              </button>
            ))}
          </div>
        </Card>

        <Card
          title="Search"
          subtitle={
            isNews
              ? "Arbitrary search mode: fill in any one of product, brand, category or keywords"
              : "What to look for"
          }
          className="mb-4"
        >
          {isNews && newsProviders.length > 0 && (
            <p className="text-xs text-plum/60 mb-3">
              Providers: {newsProviders.map((p) => `${p.name} (${p.available ? "available" : "unavailable"})`).join(", ")}
            </p>
          )}
          <div className="grid grid-cols-1 md:grid-cols-2 gap-x-5">
            <FormField
              field={{
                name: "product",
                label: isNews ? "Product (optional)" : "Product / keyword",
                type: "string",
                validation: { required: !isNews },
              }}
              value={product}
              onChange={setProduct}
            />
            <FormField
              field={{ name: "brand", label: "Brand (optional)", type: "string" }}
              value={brand}
              onChange={setBrand}
            />
            {isNews && (
              <>
                <FormField
                  field={{ name: "category", label: "Category / industry (optional)", type: "string" }}
                  value={productCategory}
                  onChange={setProductCategory}
                />
                <FormField
                  field={{
                    name: "competitors", label: "Competitors (optional)", type: "array",
                    description: "Comma-separated -- drives competitor-activity queries",
                  }}
                  value={competitorsText.split(",").map((s) => s.trim()).filter(Boolean)}
                  onChange={(arr) => setCompetitorsText(arr.join(", "))}
                />
              </>
            )}
            <FormField
              field={{ name: "keywords", label: "Extra keywords", type: "array", description: "Comma-separated" }}
              value={keywordsText.split(",").map((s) => s.trim()).filter(Boolean)}
              onChange={(arr) => setKeywordsText(arr.join(", "))}
            />
            {(MARKETPLACE_OPTIONS[platform] || []).length > 1 ? (
              <FormField
                field={{
                  name: "marketplace",
                  label: "Marketplace",
                  type: "enum",
                  validation: { required: true },
                  options: (MARKETPLACE_OPTIONS[platform] || []).map((m) => ({ value: m, label: m })),
                }}
                value={marketplace}
                onChange={setMarketplace}
              />
            ) : (
              <div className="mb-3">
                <label className="block text-sm font-medium text-plum mb-1">
                  Marketplace<span className="text-coral"> *</span>
                </label>
                <input
                  type="text"
                  value={marketplace}
                  disabled
                  readOnly
                  className="w-full rounded-lg border border-violet/15 bg-lilac/30 px-3 py-1.5 text-sm text-plum/70 cursor-not-allowed"
                />
              </div>
            )}
            <div className="mb-3">
              <label className="block text-sm font-medium text-plum mb-1">Date range</label>
              <select
                value={dateRangeSelection}
                onChange={(e) => setDateRangeSelection(e.target.value)}
                className="w-full rounded-lg border border-violet/25 bg-white px-3 py-1.5 text-sm text-plum focus:outline-none focus:ring-2 focus:ring-violet/40"
              >
                {DATE_RANGE_GROUPS.map((group) => (
                  <optgroup key={group.label} label={group.label}>
                    {group.options.map((opt) => (
                      <option key={opt.value} value={opt.value}>
                        {opt.label}
                      </option>
                    ))}
                  </optgroup>
                ))}
              </select>
            </div>
            {dateRangeSelection === "custom" && (
              <div className="grid grid-cols-2 gap-4 mb-3">
                <div>
                  <label className="block text-sm font-medium text-plum mb-1">Start date</label>
                  <input
                    type="date"
                    value={customStart}
                    max={customEnd || undefined}
                    onChange={(e) => setCustomStart(e.target.value)}
                    className="w-full rounded-lg border border-violet/25 bg-white px-3 py-1.5 text-sm text-plum focus:outline-none focus:ring-2 focus:ring-violet/40"
                  />
                </div>
                <div>
                  <label className="block text-sm font-medium text-plum mb-1">End date</label>
                  <input
                    type="date"
                    value={customEnd}
                    min={customStart || undefined}
                    max={todayISO()}
                    onChange={(e) => setCustomEnd(e.target.value)}
                    className="w-full rounded-lg border border-violet/25 bg-white px-3 py-1.5 text-sm text-plum focus:outline-none focus:ring-2 focus:ring-violet/40"
                  />
                </div>
              </div>
            )}
          </div>
        </Card>

        <Card title="Limits" subtitle="How much to collect" className="mb-4">
          <div className="grid grid-cols-1 md:grid-cols-2 gap-x-5">
            <FormField
              field={{
                name: "max_products",
                label: "Max products/videos/posts",
                type: "integer",
                description: "0 = unlimited (collect everything found)",
                validation: { minimum: 0, maximum: 500 },
              }}
              value={maxProducts}
              onChange={setMaxProducts}
            />
            <FormField
              field={{ name: "max_pages", label: "Max search pages", type: "integer", validation: { minimum: 0, maximum: 50 } }}
              value={maxPages}
              onChange={setMaxPages}
            />
          </div>
        </Card>

        <Card
          title="Platform options"
          subtitle={`Options specific to ${platform || "the selected platform"} (variants, reviews, seller info, etc.)`}
          className="mb-4"
        >
          {schemaLoading && <LoadingSpinner label="Loading platform options…" />}
          {schemaError && <p className="text-sm text-coral">{schemaError}</p>}
          {schema && !schemaLoading && (
            <div className="grid grid-cols-1 md:grid-cols-2 gap-x-5">
              {schema.fields.map((f) => (
                <FormField
                  key={f.name}
                  field={f}
                  value={platformValues[f.name]}
                  onChange={(v) => setPlatformValues((prev) => ({ ...prev, [f.name]: v }))}
                />
              ))}
              {schema.fields.length === 0 && (
                <p className="text-sm text-plum/50">No extra options for this platform.</p>
              )}
            </div>
          )}
        </Card>

        {isNews && (
          <Card title="Scheduling" subtitle="Run once now, or save a recurring monitor" className="mb-4">
            <FormField
              field={{
                name: "frequency", label: "Frequency", type: "enum",
                options: [
                  { value: "once", label: "Run once now" },
                  { value: "6h", label: "Every 6 hours" },
                  { value: "daily", label: "Daily" },
                  { value: "weekly", label: "Weekly" },
                ],
              }}
              value={newsFrequency}
              onChange={setNewsFrequency}
            />
            {newsFrequency !== "once" && (
              <p className="text-xs text-plum/50 -mt-2">
                Saves a Scheduled News Monitoring config; the scheduler dispatches a job for it whenever
                it's due. Manage saved monitors from the Jobs Monitor page.
              </p>
            )}
          </Card>
        )}

        <Card title="Output" subtitle="Export formats for this job" className="mb-4">
          <div className="flex gap-4">
            {["json", "csv", "excel"].map((fmt) => (
              <label key={fmt} className="flex items-center gap-2 text-sm font-medium text-plum capitalize">
                <input
                  type="checkbox"
                  className="accent-violet"
                  checked={formats.includes(fmt)}
                  onChange={() => toggleFormat(fmt)}
                />
                {fmt}
              </label>
            ))}
          </div>
        </Card>

        {submitError && (
          <p className="text-sm text-coral mb-3">Could not start the job: {submitError}</p>
        )}

        <Button
          type="submit"
          disabled={
            submitting ||
            !platform ||
            (isNews
              ? !(product || brand || productCategory || keywordsText.trim())
              : !product) ||
            (dateRangeSelection === "custom" && (!customStart || !customEnd))
          }
          className="w-full justify-center py-2.5"
        >
          {submitting
            ? isNews && newsFrequency !== "once"
              ? "Saving monitor…"
              : "Starting extraction…"
            : isNews && newsFrequency !== "once"
              ? "Save Scheduled Monitor"
              : "Start Extraction"}
        </Button>
      </form>
    </div>
  );
}
