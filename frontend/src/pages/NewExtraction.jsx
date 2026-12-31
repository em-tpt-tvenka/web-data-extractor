import { useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import PageLayout from "../components/PageLayout.jsx";
import Alert from "../components/Alert.jsx";
import Button from "../components/Button.jsx";
import Card from "../components/Card.jsx";
import FormField from "../components/FormField.jsx";
import LoadingSpinner from "../components/LoadingSpinner.jsx";
import SegmentedControl from "../components/SegmentedControl.jsx";
import { CheckboxChips, Field, TextInput } from "../components/inputs.jsx";
import Select from "../components/Select.jsx";
import {
  listPlatforms,
  getConfigSchema,
  categoryOf,
  MARKETPLACE_OPTIONS,
  defaultMarketplace,
  listNewsProviders,
} from "../api/platforms.js";
import { createScrapeJob } from "../api/scraping.js";
import { createNewsConfig } from "../api/newsConfigs.js";
import { DATE_RANGE_GROUPS, resolveDateRange } from "../lib/dateRange.js";
import { platformLabel } from "../lib/labels.js";

const CATEGORIES = ["E-commerce", "Social Media", "News & Media"].map((c) => ({ value: c, label: c }));
const FORMATS = [
  { value: "json", label: "JSON" },
  { value: "csv", label: "CSV" },
  { value: "excel", label: "Excel" },
];
const FREQUENCIES = [
  { value: "once", label: "Run once now" },
  { value: "6h", label: "Every 6 hours" },
  { value: "daily", label: "Daily" },
  { value: "weekly", label: "Weekly" },
];
const DATE_RANGE_LABELS = Object.fromEntries(
  DATE_RANGE_GROUPS.flatMap((g) => g.options.map((o) => [o.value, o.label])),
);

function todayISO() {
  return new Date().toISOString().slice(0, 10);
}

/** What will be run, next to the form, with the submit button. */
function Summary({ rows, children }) {
  return (
    <Card title="Summary" className="xl:sticky xl:top-5">
      <dl className="text-sm divide-y divide-violet/15 mb-4">
        {rows.map(([label, value]) => (
          <div key={label} className="flex justify-between gap-4 py-2 first:pt-0">
            <dt className="text-muted shrink-0">{label}</dt>
            <dd className="font-medium text-plum text-right break-words min-w-0">{value || "—"}</dd>
          </div>
        ))}
      </dl>
      {children}
    </Card>
  );
}

export default function NewExtraction() {
  const navigate = useNavigate();
  const [category, setCategory] = useState("E-commerce");
  const [allPlatforms, setAllPlatforms] = useState(null);
  const [platformsError, setPlatformsError] = useState(null);
  const [platform, setPlatform] = useState("");
  const [schema, setSchema] = useState(null);
  const [schemaError, setSchemaError] = useState(null);

  const [product, setProduct] = useState("");
  const [brand, setBrand] = useState("");
  const [keywords, setKeywords] = useState([]);
  const [marketplace, setMarketplace] = useState("");
  const [maxProducts, setMaxProducts] = useState(20);
  const [maxPages, setMaxPages] = useState(1);
  const [dateRangeSelection, setDateRangeSelection] = useState("last_1_year");
  const [customStart, setCustomStart] = useState("");
  const [customEnd, setCustomEnd] = useState(todayISO());
  const [formats, setFormats] = useState(["json", "excel"]);
  const [platformValues, setPlatformValues] = useState({});

  // Google News only
  const [productCategory, setProductCategory] = useState(""); // search.category (product category/industry)
  const [competitors, setCompetitors] = useState([]);
  const [newsFrequency, setNewsFrequency] = useState("once");
  const [newsProviders, setNewsProviders] = useState([]);

  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState(null);
  const [submitted, setSubmitted] = useState(null); // { job } or { monitor }

  const isNews = platform === "google_news";
  const recurring = isNews && newsFrequency !== "once";

  useEffect(() => {
    listPlatforms().then(setAllPlatforms).catch((err) => setPlatformsError(err.message));
  }, []);

  const platformsInCategory = useMemo(
    () => (allPlatforms || []).filter((p) => categoryOf(p) === category),
    [allPlatforms, category],
  );

  useEffect(() => {
    if (isNews) listNewsProviders().then(setNewsProviders).catch(() => setNewsProviders([]));
  }, [isNews]);

  useEffect(() => {
    if (platformsInCategory.length && !platformsInCategory.includes(platform)) {
      setPlatform(platformsInCategory[0]);
    }
  }, [platformsInCategory]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!platform) return undefined;
    let cancelled = false; // a slower answer for the previous platform must not win
    setMarketplace(defaultMarketplace(platform));
    setSchema(null);
    setSchemaError(null);
    getConfigSchema(platform)
      .then((s) => {
        if (cancelled) return;
        setPlatformValues(Object.fromEntries(s.fields.map((f) => [f.name, f.default])));
        setSchema(s);
      })
      .catch((err) => !cancelled && setSchemaError(err.message));
    return () => { cancelled = true; };
  }, [platform]);

  async function handleSubmit(e) {
    e.preventDefault();
    setSubmitError(null);
    setSubmitted(null);
    setSubmitting(true);
    try {
      if (recurring) {
        // Recurring: save a Scheduled News Monitoring config instead of a
        // one-off job -- Celery beat dispatches a normal google_news job
        // for it whenever it's due (see app.platforms.google_news.scheduler).
        const monitor = await createNewsConfig({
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
        setSubmitted({ monitor });
      } else {
        const job = await createScrapeJob({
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
        setSubmitted({ job });
      }
    } catch (err) {
      setSubmitError(err.message);
    } finally {
      setSubmitting(false);
    }
  }

  const customRange = dateRangeSelection === "custom";
  const missing = !platform
    ? "Choose a platform."
    : isNews && !(product || brand || productCategory || keywords.length)
      ? "Enter a product, brand, category or keyword."
      : !isNews && !product
        ? "Enter a product or keyword."
        : customRange && (!customStart || !customEnd)
          ? "Choose a start and end date."
          : null;

  const marketplaces = MARKETPLACE_OPTIONS[platform] || [];
  const summary = [
    ["Platform", platform && platformLabel(platform)],
    ["Search", [product, brand, isNews && productCategory].filter(Boolean).join(", ") || keywords.join(", ")],
    ["Marketplace", marketplace],
    ["Date range", customRange ? `${customStart || "…"} to ${customEnd || "…"}` : DATE_RANGE_LABELS[dateRangeSelection]],
    ["Max items", maxProducts === 0 ? "Unlimited" : maxProducts ?? 20],
    ["Export", FORMATS.filter((f) => formats.includes(f.value)).map((f) => f.label).join(", ") || "JSON"],
    ...(isNews ? [["Frequency", FREQUENCIES.find((f) => f.value === newsFrequency)?.label]] : []),
  ];

  return (
    <PageLayout title="New Extraction" description="Choose a platform, describe what to look for, and start collecting.">
      <form onSubmit={handleSubmit} className="grid grid-cols-1 xl:grid-cols-[minmax(0,1fr)_320px] gap-4 items-start">
        <div className="min-w-0 space-y-4">
          <Card title="Platform" subtitle="Choose where to collect data from">
            <SegmentedControl label="Category" options={CATEGORIES} value={category} onChange={setCategory} className="mb-4" />
            {platformsError && <Alert tone="error">Could not load platforms: {platformsError}</Alert>}
            {!allPlatforms && !platformsError && <LoadingSpinner label="Loading platforms…" />}
            <div className="flex flex-wrap gap-2">
              {platformsInCategory.map((p) => (
                <button
                  type="button"
                  key={p}
                  aria-pressed={platform === p}
                  onClick={() => setPlatform(p)}
                  className={`h-8 px-3 rounded-lg text-xs font-medium border transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-violet-500 ${
                    platform === p
                      ? "border-violet-600 bg-violet-50 text-violet-700 ring-1 ring-violet-600"
                      : "border-violet/30 text-plum hover:border-violet-500"
                  }`}
                >
                  {platformLabel(p)}
                </button>
              ))}
            </div>
          </Card>

          <Card
            title="Search"
            subtitle={isNews ? "Fill in at least one of product, brand, category or keywords" : "What to look for"}
          >
            {isNews && newsProviders.length > 0 && (
              <p className="text-xs text-muted mb-3">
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
              <FormField field={{ name: "brand", label: "Brand (optional)", type: "string" }} value={brand} onChange={setBrand} />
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
                      description: "Also searches for news about these competitors",
                    }}
                    value={competitors}
                    onChange={setCompetitors}
                  />
                </>
              )}
              <FormField
                field={{ name: "keywords", label: "Extra keywords (optional)", type: "array" }}
                value={keywords}
                onChange={setKeywords}
              />
              <Field label="Marketplace" htmlFor="field-marketplace" required>
                <Select
                  id="field-marketplace"
                  value={marketplace}
                  disabled={marketplaces.length < 2}
                  onChange={(e) => setMarketplace(e.target.value)}
                >
                  {marketplaces.map((m) => <option key={m} value={m}>{m}</option>)}
                </Select>
              </Field>
              <Field label="Date range" htmlFor="field-date-range">
                <Select id="field-date-range" value={dateRangeSelection} onChange={(e) => setDateRangeSelection(e.target.value)}>
                  {DATE_RANGE_GROUPS.map((group) => (
                    <optgroup key={group.label} label={group.label}>
                      {group.options.map((opt) => <option key={opt.value} value={opt.value}>{opt.label}</option>)}
                    </optgroup>
                  ))}
                </Select>
              </Field>
              {customRange && (
                <div className="grid grid-cols-2 gap-4">
                  <Field label="Start date" htmlFor="field-start" required>
                    <TextInput
                      id="field-start" type="date" value={customStart} max={customEnd || undefined}
                      onChange={(e) => setCustomStart(e.target.value)}
                    />
                  </Field>
                  <Field label="End date" htmlFor="field-end" required>
                    <TextInput
                      id="field-end" type="date" value={customEnd} min={customStart || undefined} max={todayISO()}
                      onChange={(e) => setCustomEnd(e.target.value)}
                    />
                  </Field>
                </div>
              )}
            </div>
          </Card>

          <Card title="Limits and output" subtitle="How much to collect, and the files to export">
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
            <p className="text-sm font-medium text-plum mb-1.5">Export formats</p>
            <CheckboxChips label="Export formats" options={FORMATS} value={formats} onChange={setFormats} />
          </Card>

          <Card
            title="Platform options"
            subtitle={`Options specific to ${platform ? platformLabel(platform) : "the selected platform"} (variants, reviews, seller info, etc.)`}
          >
            {schemaError && <Alert tone="error">Could not load the options: {schemaError}</Alert>}
            {!schema && !schemaError && <LoadingSpinner label="Loading platform options…" />}
            {schema?.fields.length === 0 && <p className="text-sm text-muted">No extra options for this platform.</p>}
            {schema?.fields.length > 0 && (
              // Keyed by platform so no typed text carries over between platforms.
              <div key={platform} className="grid grid-cols-1 md:grid-cols-2 gap-x-5">
                {schema.fields.map((f) => (
                  <FormField
                    key={f.name}
                    field={f}
                    value={platformValues[f.name]}
                    onChange={(v) => setPlatformValues((prev) => ({ ...prev, [f.name]: v }))}
                  />
                ))}
              </div>
            )}
          </Card>

          {isNews && (
            <Card title="Scheduling" subtitle="Run once now, or save a recurring monitor">
              <FormField
                field={{
                  name: "frequency", label: "Frequency", type: "enum", options: FREQUENCIES,
                  description: recurring ? "Saves a monitor; the scheduler starts a job for it whenever it is due." : undefined,
                }}
                value={newsFrequency}
                onChange={setNewsFrequency}
              />
            </Card>
          )}
        </div>

        <Summary rows={summary}>
          {submitError && <Alert tone="error" className="mb-3">Could not start: {submitError}</Alert>}
          {submitted && (
            <Alert
              tone="success"
              className="mb-3"
              action={<Button size="sm" variant="secondary" onClick={() => navigate("/jobs")}>Go to Jobs Monitor</Button>}
            >
              {submitted.job ? (
                <>Extraction started for <b>{platformLabel(submitted.job.platform)}</b>.<br /><code className="text-xs break-all">{submitted.job.job_id}</code></>
              ) : (
                <>News monitor saved ({submitted.monitor.frequency}). Its first job runs at the next scheduler pass.<br /><code className="text-xs break-all">{submitted.monitor.config_id}</code></>
              )}
            </Alert>
          )}
          <Button type="submit" disabled={submitting || Boolean(missing)} className="w-full !h-11">
            {submitting
              ? recurring ? "Saving monitor…" : "Starting extraction…"
              : recurring ? "Save scheduled monitor" : "Start extraction"}
          </Button>
          {missing && <p className="text-xs text-muted text-center mt-2">{missing}</p>}
        </Summary>
      </form>
    </PageLayout>
  );
}
