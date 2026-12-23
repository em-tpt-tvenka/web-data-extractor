import { useEffect, useMemo, useState } from "react";
import PageHeader from "../components/PageHeader.jsx";
import Card from "../components/Card.jsx";
import Button from "../components/Button.jsx";
import Badge from "../components/Badge.jsx";
import DataTable from "../components/DataTable.jsx";
import LoadingSpinner from "../components/LoadingSpinner.jsx";
import WizardSteps from "../components/WizardSteps.jsx";
import MultiSelectPicker from "../components/MultiSelectPicker.jsx";
import { formatIST } from "../lib/formatTime.js";
import {
  getReportConfigSchema,
  getReportScopeOptions,
  createReport,
  listReports,
  getReportMetrics,
  pdfDownloadUrl,
  excelDownloadUrl,
  pptxDownloadUrl,
} from "../api/reports.js";
import { ECOMMERCE_PLATFORMS, SOCIAL_PLATFORMS } from "../api/platforms.js";

const AVAILABLE_FORMATS = ["pdf", "pptx", "xlsx"];
const DEFAULT_FORMATS = ["pdf", "pptx"];
const TOTAL_STEPS = 6;

// Sections that belong to the pricing/availability/seller domain -- every
// other section in the schema is a review/sentiment one. Mirrors
// app/reporting/constants.py's PRICING_SECTIONS, since the frontend has no
// access to the Python constants directly.
const PRICING_SECTION_IDS = ["price_comparison", "availability_analysis", "seller_comparison"];
const PRICING_REPORT_TYPES = ["pricing_intelligence"];

function humanize(value) {
  return (value || "").replaceAll("_", " ").replace(/\b\w/g, (c) => c.toUpperCase());
}

function sectionsForType(allSections, reportType) {
  const isPricing = PRICING_REPORT_TYPES.includes(reportType);
  return (allSections || []).filter((s) => PRICING_SECTION_IDS.includes(s) === isPricing);
}

export default function AnalyticsReports() {
  const [schema, setSchema] = useState(null);
  const [scopeOptions, setScopeOptions] = useState(null);

  const [step, setStep] = useState(1);
  const [reportType, setReportType] = useState("");
  const [platforms, setPlatforms] = useState([]);
  const [brands, setBrands] = useState([]);
  const [categories, setCategories] = useState([]);
  const [products, setProducts] = useState([]);
  const [sellers, setSellers] = useState([]);
  const [sections, setSections] = useState([]);
  const [collectionStrategy, setCollectionStrategy] = useState("existing");
  const [outputFormats, setOutputFormats] = useState(DEFAULT_FORMATS);

  const [generating, setGenerating] = useState(false);
  const [error, setError] = useState(null);
  const [submitted, setSubmitted] = useState(false);
  const [reports, setReports] = useState([]);
  const [metricsByReport, setMetricsByReport] = useState({});

  function refreshReports() {
    listReports()
      .then((r) => setReports(r.reports || []))
      .catch(() => setReports([]));
  }

  useEffect(() => {
    getReportConfigSchema()
      .then((s) => {
        setSchema(s);
        const first = s.report_types?.[0] || "";
        setReportType(first);
        setSections(sectionsForType(s.sections, first));
      })
      .catch(() => {});
    getReportScopeOptions().then(setScopeOptions).catch(() => setScopeOptions(null));
    refreshReports();
  }, []);

  useEffect(() => {
    const unfinished = reports.filter((r) => r.status !== "completed" && r.status !== "failed");
    if (!unfinished.length) return;
    const t = setInterval(refreshReports, 4000);
    return () => clearInterval(t);
  }, [reports]);

  function handleReportTypeChange(value) {
    setReportType(value);
    setSections(sectionsForType(schema?.sections, value));
  }

  const platformOptions = useMemo(() => {
    const fromData = scopeOptions?.platforms || [];
    const fallback = [...ECOMMERCE_PLATFORMS, ...SOCIAL_PLATFORMS];
    const all = fromData.length ? fromData : fallback;
    return all.map((p) => ({ value: p, label: humanize(p) }));
  }, [scopeOptions]);

  const brandOptions = useMemo(
    () => (scopeOptions?.brands || []).map((b) => ({ value: b, label: b })),
    [scopeOptions]
  );
  const categoryOptions = useMemo(
    () => (scopeOptions?.categories || []).map((c) => ({ value: c, label: c })),
    [scopeOptions]
  );
  const productOptions = useMemo(
    () => (scopeOptions?.products || []).map((p) => ({
      value: p.id, label: `${p.name || p.id} (${p.platform})`,
    })),
    [scopeOptions]
  );
  const sellerOptions = useMemo(
    () => (scopeOptions?.sellers || []).map((s) => ({
      value: s.id, label: `${s.name || s.id} (${s.platform})`,
    })),
    [scopeOptions]
  );

  const sectionOptions = useMemo(
    () => sectionsForType(schema?.sections, reportType).map((s) => ({ value: s, label: humanize(s) })),
    [schema, reportType]
  );

  async function loadMetrics(reportId) {
    try {
      const m = await getReportMetrics(reportId);
      setMetricsByReport((prev) => ({ ...prev, [reportId]: m }));
    } catch {
      // no summary metrics available yet for this report
    }
  }

  async function handleGenerate() {
    setGenerating(true);
    setError(null);
    try {
      await createReport({
        report_type: reportType,
        summary_type: reportType,
        platforms,
        brands,
        categories,
        products,
        sellers,
        include_sections: sections,
        output_formats: outputFormats,
      });
      setSubmitted(true);
      refreshReports();
    } catch (err) {
      setError(err.message);
    } finally {
      setGenerating(false);
    }
  }

  function startAnother() {
    setSubmitted(false);
    setStep(1);
  }

  function toggleFormat(fmt) {
    setOutputFormats((prev) => (prev.includes(fmt) ? prev.filter((f) => f !== fmt) : [...prev, fmt]));
  }

  const isPricing = PRICING_REPORT_TYPES.includes(reportType);

  return (
    <div>
      <PageHeader title="Analytics & Reports" breadcrumb="Workspace / Analytics & Reports" />

      <Card title="Create a new report" className="mb-4">
        {!schema ? (
          <LoadingSpinner label="Loading report options…" />
        ) : submitted ? (
          <div className="py-3">
            <p className="text-sm text-plum mb-2.5">
              Report queued. It will appear in "Generated reports" below once processing finishes.
            </p>
            <Button onClick={startAnother}>Create another report</Button>
          </div>
        ) : (
          <>
            {step === 1 && (
              <>
                <WizardSteps
                  step={1} total={TOTAL_STEPS} title="Report category"
                  onNext={() => setStep(2)}
                />
                <label className="block text-sm font-medium text-plum mb-1">Report type</label>
                <select
                  value={reportType}
                  onChange={(e) => handleReportTypeChange(e.target.value)}
                  className="w-full rounded-lg border border-violet/25 bg-white px-3 py-1.5 text-sm"
                >
                  {schema.report_types.map((t) => (
                    <option key={t} value={t}>{humanize(t)}</option>
                  ))}
                </select>
                <p className="text-xs text-plum/50 mt-2">
                  {isPricing
                    ? "Compares price, discount, availability and seller data across platforms -- not review/sentiment analytics."
                    : "Review/sentiment analytics across marketplace reviews."}
                </p>
              </>
            )}

            {step === 2 && (
              <>
                <WizardSteps
                  step={2} total={TOTAL_STEPS} title="Analysis scope"
                  onBack={() => setStep(1)} onNext={() => setStep(3)}
                />
                <p className="text-xs text-plum/50 mb-4">
                  Leave a field empty to include everything currently stored for that dimension.
                </p>
                <div className="grid grid-cols-1 md:grid-cols-2 gap-x-5">
                  <MultiSelectPicker label="Products" options={productOptions} value={products} onChange={setProducts} previewLimit={10} selectedFirst />
                  <MultiSelectPicker label="Brands" options={brandOptions} value={brands} onChange={setBrands} previewLimit={10} selectedFirst />
                  <MultiSelectPicker label="Platforms" options={platformOptions} value={platforms} onChange={setPlatforms} selectedFirst />
                  <MultiSelectPicker label="Sellers" options={sellerOptions} value={sellers} onChange={setSellers} previewLimit={10} selectedFirst />
                </div>
                {!scopeOptions?.products?.length && (
                  <p className="text-xs text-plum/40 mt-1">
                    Categories: {categoryOptions.length ? null : "none scraped yet."}
                  </p>
                )}
                {categoryOptions.length > 0 && (
                  <MultiSelectPicker label="Categories" options={categoryOptions} value={categories} onChange={setCategories} previewLimit={10} selectedFirst />
                )}
              </>
            )}

            {step === 3 && (
              <>
                <WizardSteps
                  step={3} total={TOTAL_STEPS} title="Analysis modules"
                  onBack={() => setStep(2)} onNext={() => setStep(4)}
                />
                <MultiSelectPicker
                  label={isPricing ? "Pricing / availability / seller modules" : "Review analytics sections"}
                  description="Sections to include in the generated report."
                  options={sectionOptions}
                  value={sections}
                  onChange={setSections}
                />
              </>
            )}

            {step === 4 && (
              <>
                <WizardSteps
                  step={4} total={TOTAL_STEPS} title="Data collection strategy"
                  onBack={() => setStep(3)} onNext={() => setStep(5)}
                />
                <div className="space-y-2">
                  <label className="flex items-center gap-2 text-sm font-medium text-plum">
                    <input type="radio" checked={collectionStrategy === "existing"}
                           onChange={() => setCollectionStrategy("existing")} className="accent-violet" />
                    Use existing data
                  </label>
                  <label className="flex items-center gap-2 text-sm font-medium text-plum/40 cursor-not-allowed">
                    <input type="radio" disabled className="accent-violet" />
                    Refresh scraped data before generating <Badge>Coming soon</Badge>
                  </label>
                  <label className="flex items-center gap-2 text-sm font-medium text-plum/40 cursor-not-allowed">
                    <input type="radio" disabled className="accent-violet" />
                    Fill missing data only <Badge>Coming soon</Badge>
                  </label>
                </div>
              </>
            )}

            {step === 5 && (
              <>
                <WizardSteps
                  step={5} total={TOTAL_STEPS} title="Output formats"
                  onBack={() => setStep(4)} onNext={() => setStep(6)}
                />
                <div className="flex gap-4">
                  {AVAILABLE_FORMATS.map((fmt) => (
                    <label key={fmt} className="flex items-center gap-2 text-sm font-medium uppercase">
                      <input
                        type="checkbox"
                        className="accent-violet"
                        checked={outputFormats.includes(fmt)}
                        onChange={() => toggleFormat(fmt)}
                      />
                      {fmt}
                    </label>
                  ))}
                </div>
              </>
            )}

            {step === 6 && (
              <>
                <WizardSteps
                  step={6} total={TOTAL_STEPS} title="Review & generate"
                  onBack={() => setStep(5)} onNext={handleGenerate}
                  nextLabel="Generate report" nextBusy={generating}
                />
                <ul className="text-sm text-plum/80 space-y-1 mb-3">
                  <li><b>Report type:</b> {humanize(reportType)}</li>
                  <li><b>Products:</b> {products.length || "all"}</li>
                  <li><b>Brands:</b> {brands.length ? brands.join(", ") : "all"}</li>
                  <li><b>Platforms:</b> {platforms.length ? platforms.join(", ") : "all"}</li>
                  <li><b>Sellers:</b> {sellers.length || "all"}</li>
                  <li><b>Modules:</b> {sections.map(humanize).join(", ") || "none selected"}</li>
                  <li><b>Data collection:</b> Use existing data</li>
                  <li><b>Output formats:</b> {outputFormats.join(", ").toUpperCase()}</li>
                </ul>
                {error && <p className="text-sm text-coral mb-3">{error}</p>}
              </>
            )}
          </>
        )}
      </Card>

      <Card title="Generated reports">
        <DataTable
          keyField="report_id"
          emptyMessage="No reports generated yet."
          columns={[
            { key: "report_type", label: "Type", render: (r) => <span>{humanize(r.report_type)}</span> },
            {
              key: "status",
              label: "Status",
              render: (r) => {
                const items = [];
                if (r.error) items.push({ label: "error", text: r.error });
                if (r.unsupported_sections && Object.keys(r.unsupported_sections).length) {
                  items.push(
                    ...Object.entries(r.unsupported_sections).map(([section, reason]) => ({
                      label: section.replaceAll("_", " "),
                      text: reason,
                    }))
                  );
                }
                return <Badge status={r.status} title={items.length ? items : undefined} />;
              },
            },
            { key: "insight_count", label: "Insights" },
            {
              key: "created_at",
              label: "Created",
              render: (r) => formatIST(r.created_at),
            },
            {
              key: "actions",
              label: "",
              render: (r) => (
                <div className="flex gap-2 flex-wrap">
                  {r.artifacts?.pdf && (
                    <a href={pdfDownloadUrl(r.report_id)} target="_blank" rel="noreferrer">
                      <Button variant="secondary">PDF</Button>
                    </a>
                  )}
                  {r.artifacts?.excel && (
                    <a href={excelDownloadUrl(r.report_id)} target="_blank" rel="noreferrer">
                      <Button variant="secondary">Excel</Button>
                    </a>
                  )}
                  {r.artifacts?.pptx && (
                    <a href={pptxDownloadUrl(r.report_id)} target="_blank" rel="noreferrer">
                      <Button variant="secondary">PPT</Button>
                    </a>
                  )}
                  <Button variant="ghost" onClick={() => loadMetrics(r.report_id)}>
                    Metrics
                  </Button>
                </div>
              ),
            },
          ]}
          rows={reports}
        />
      </Card>

      {Object.entries(metricsByReport).map(([reportId, metrics]) => (
        <Card key={reportId} title={`Metrics — ${reportId}`} className="mt-4">
          <pre className="text-xs bg-lilac/50 rounded-xl p-3 overflow-x-auto">
            {JSON.stringify(metrics, null, 2)}
          </pre>
        </Card>
      ))}
    </div>
  );
}
