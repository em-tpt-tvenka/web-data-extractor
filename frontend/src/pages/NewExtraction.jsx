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
} from "../api/platforms.js";
import { createScrapeJob, DATE_RANGE_TYPES } from "../api/scraping.js";
import { trackJob } from "../lib/jobTracker.js";

const DATE_RANGE_LABELS = {
  last_1_year: "Last 1 year",
  last_2_years: "Last 2 years",
  monthly: "Monthly",
  quarterly: "Quarterly",
};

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
  const [dateRangeType, setDateRangeType] = useState("last_1_year");
  const [formats, setFormats] = useState(["json", "excel"]);
  const [platformValues, setPlatformValues] = useState({});

  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState(null);
  const [submitted, setSubmitted] = useState(null);

  useEffect(() => {
    listPlatforms().then(setAllPlatforms).catch(() => setAllPlatforms([]));
  }, []);

  const platformsInCategory = useMemo(() => {
    const known = category === "E-commerce" ? ECOMMERCE_PLATFORMS : SOCIAL_PLATFORMS;
    return allPlatforms.filter((p) => known.includes(p) && categoryOf(p) === category);
  }, [allPlatforms, category]);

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
    try {
      const result = await createScrapeJob({
        platform,
        product,
        brand,
        keywords: keywordsText.split(",").map((s) => s.trim()).filter(Boolean),
        marketplace,
        maxProducts: Number(maxProducts) || 20,
        maxPages: Number(maxPages),
        dateRangeType,
        formats,
        platformOptions: platformValues,
      });
      trackJob({
        job_id: result.job_id,
        platform: result.platform,
        status: result.status,
        created_at: result.created_at,
        label: product || result.platform,
      });
      setSubmitted(result);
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
        <Card className="mb-6 border-emerald-200">
          <p className="text-sm text-plum">
            Extraction job <span className="font-mono font-semibold">{submitted.job_id}</span> started
            for <span className="font-semibold">{submitted.platform}</span>.
          </p>
          <div className="mt-3 flex gap-3">
            <Button onClick={() => navigate("/jobs")}>Go to Jobs Monitor</Button>
            <Button variant="secondary" onClick={() => setSubmitted(null)}>
              Start another
            </Button>
          </div>
        </Card>
      )}

      <form onSubmit={handleSubmit}>
        <Card title="Platform" subtitle="Choose where to collect data from" className="mb-6">
          <div className="flex gap-2 mb-4">
            {["E-commerce", "Social Media"].map((c) => (
              <button
                type="button"
                key={c}
                onClick={() => setCategory(c)}
                className={`px-4 py-2 rounded-xl text-sm font-semibold ${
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
                className={`px-4 py-2 rounded-xl text-sm font-medium capitalize border ${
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

        <Card title="Search" subtitle="What to look for" className="mb-6">
          <div className="grid grid-cols-1 md:grid-cols-2 gap-x-6">
            <FormField
              field={{ name: "product", label: "Product / keyword", type: "string", validation: { required: true } }}
              value={product}
              onChange={setProduct}
            />
            <FormField
              field={{ name: "brand", label: "Brand (optional)", type: "string" }}
              value={brand}
              onChange={setBrand}
            />
            <FormField
              field={{ name: "keywords", label: "Extra keywords", type: "array", description: "Comma-separated" }}
              value={keywordsText.split(",").map((s) => s.trim()).filter(Boolean)}
              onChange={(arr) => setKeywordsText(arr.join(", "))}
            />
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
            <FormField
              field={{
                name: "date_range",
                label: "Date range",
                type: "enum",
                options: DATE_RANGE_TYPES.map((d) => ({ value: d, label: DATE_RANGE_LABELS[d] })),
              }}
              value={dateRangeType}
              onChange={setDateRangeType}
            />
          </div>
        </Card>

        <Card title="Limits" subtitle="How much to collect" className="mb-6">
          <div className="grid grid-cols-1 md:grid-cols-2 gap-x-6">
            <FormField
              field={{ name: "max_products", label: "Max products/videos/posts", type: "integer", validation: { minimum: 1, maximum: 500 } }}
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
          className="mb-6"
        >
          {schemaLoading && <LoadingSpinner label="Loading platform options…" />}
          {schemaError && <p className="text-sm text-coral">{schemaError}</p>}
          {schema && !schemaLoading && (
            <div className="grid grid-cols-1 md:grid-cols-2 gap-x-6">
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

        <Card title="Output" subtitle="Export formats for this job" className="mb-6">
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
          <p className="text-sm text-coral mb-4">Could not start the job: {submitError}</p>
        )}

        <Button type="submit" disabled={submitting || !product || !platform} className="w-full justify-center py-3">
          {submitting ? "Starting extraction…" : "Start Extraction"}
        </Button>
      </form>
    </div>
  );
}
