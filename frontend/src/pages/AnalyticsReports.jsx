import { useEffect, useMemo, useState } from "react";
import PageHeader from "../components/PageHeader.jsx";
import Card from "../components/Card.jsx";
import Button from "../components/Button.jsx";
import Badge from "../components/Badge.jsx";
import DataTable from "../components/DataTable.jsx";
import LoadingSpinner from "../components/LoadingSpinner.jsx";
import WizardSteps from "../components/WizardSteps.jsx";
import MultiSelectPicker from "../components/MultiSelectPicker.jsx";
import SectionPickerModal from "../components/SectionPickerModal.jsx";
import ReportSectionsModal from "../components/ReportSectionsModal.jsx";
import AddModuleModal from "../components/AddModuleModal.jsx";
import { PlusCircleIcon } from "../components/icons.jsx";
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

function humanize(value) {
  return (value || "").replaceAll("_", " ").replace(/\b\w/g, (c) => c.toUpperCase());
}

// Modules (each with its sections) usable by a report type. Everything --
// which modules/sections exist, which domain a report type reads -- comes
// from /reports/config-schema (the report_modules/report_sections
// collections); nothing about sections is hardcoded here.
function modulesForType(schema, reportType) {
  const domain = schema?.report_type_domains?.[reportType];
  return (schema?.modules || [])
    .filter((m) => !domain || m.domain === domain)
    .map((m) => ({ ...m, sections: (m.sections || []).filter((s) => s.available) }))
    .filter((m) => m.sections.length);
}

export default function AnalyticsReports() {
  const [schema, setSchema] = useState(null);
  const [schemaError, setSchemaError] = useState(null);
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
  const [sectionQuery, setSectionQuery] = useState("");
  // "View more" popup: null (closed) | "all".
  const [picker, setPicker] = useState(null);
  const [pickerModules, setPickerModules] = useState([]);
  const [pickerLoading, setPickerLoading] = useState(false);
  const [pickerError, setPickerError] = useState(null);
  const [sectionsReportId, setSectionsReportId] = useState(null);
  const [catalogOpen, setCatalogOpen] = useState(false);

  function refreshReports() {
    listReports()
      .then((r) => setReports(r.reports || []))
      .catch(() => setReports([]));
  }

  useEffect(() => {
    getReportConfigSchema()
      .then((s) => {
        setSchema(s);
        setReportType(s.report_types?.[0] || "");
      })
      .catch((err) => setSchemaError(err.message));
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
    // Keep only chosen sections the new report type can use.
    const usable = new Set(modulesForType(schema, value).flatMap((m) => m.sections.map((s) => s.section_id)));
    setSections((prev) => prev.filter((id) => usable.has(id)));
    setSectionQuery("");
  }

  // Fetched fresh each time the popup opens, so sections added to the
  // database since the page loaded are offered too.
  async function openPicker(mode) {
    setPicker(mode);
    setPickerLoading(true);
    setPickerError(null);
    try {
      const fresh = await getReportConfigSchema(reportType);
      setSchema((prev) => ({ ...prev, ...fresh }));
      setPickerModules(modulesForType(fresh, reportType));
    } catch (err) {
      setPickerError(err.message);
    } finally {
      setPickerLoading(false);
    }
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

  const typeModules = useMemo(() => modulesForType(schema, reportType), [schema, reportType]);
  const allTypeSections = useMemo(
    () => typeModules.flatMap((m) => m.sections.map((s) => ({ ...s, module_name: m.name }))),
    [typeModules]
  );
  const sectionById = useMemo(
    () => Object.fromEntries(allTypeSections.map((s) => [s.section_id, s])),
    [allTypeSections]
  );
  // Shown up front: the featured (core) sections plus anything already
  // chosen; a search looks through every section of the report type.
  const visibleSections = useMemo(() => {
    const q = sectionQuery.trim().toLowerCase();
    if (q) {
      return allTypeSections.filter(
        (s) => s.name.toLowerCase().includes(q) || (s.description || "").toLowerCase().includes(q)
      );
    }
    return allTypeSections.filter((s) => s.featured || sections.includes(s.section_id));
  }, [allTypeSections, sectionQuery, sections]);
  const hiddenCount = allTypeSections.length - allTypeSections.filter(
    (s) => s.featured || sections.includes(s.section_id)
  ).length;

  function toggleSection(id) {
    setSections((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));
  }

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

  const isPricing = schema?.report_type_domains?.[reportType] === "pricing";

  return (
    <div>
      <PageHeader title="Analytics & Reports" breadcrumb="Workspace / Analytics & Reports" />

      <Card title="Create a new report" className="mb-4">
        {schemaError && !schema ? (
          <p className="text-sm text-coral py-3">Could not load report options: {schemaError}</p>
        ) : !schema ? (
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
                <div className="mb-3">
                  <div className="flex items-end justify-between gap-3 mb-1">
                    <div>
                      <label className="block text-sm font-medium text-plum">
                        {isPricing ? "Pricing / availability / seller sections" : "Report sections"}
                      </label>
                      <p className="text-xs text-plum/50">
                        Tick the sections to include. Search for others, use View more to see every listed
                        section, or Add module to create the analysis you need.
                      </p>
                    </div>
                    <div className="flex gap-2 shrink-0">
                      <Button onClick={() => setCatalogOpen(true)}>
                        <PlusCircleIcon /> Add module
                      </Button>
                    </div>
                  </div>

                  <input
                    type="text"
                    value={sectionQuery}
                    onChange={(e) => setSectionQuery(e.target.value)}
                    placeholder="Search all sections…"
                    className="w-full rounded-lg border border-violet/25 bg-white px-3 py-1.5 text-sm text-plum mb-1.5 focus:outline-none focus:ring-2 focus:ring-violet/40"
                  />

                  {allTypeSections.length === 0 ? (
                    <p className="text-xs text-plum/40 px-1 py-2">
                      No sections are configured for this report type.
                    </p>
                  ) : (
                    <div className="rounded-lg border border-violet/15 bg-white divide-y divide-violet/10">
                      {visibleSections.length === 0 && (
                        <p className="text-xs text-plum/40 px-3 py-2">No sections match your search.</p>
                      )}
                      {visibleSections.map((s) => (
                        <label
                          key={s.section_id}
                          className={`flex items-start gap-2.5 px-3 py-1.5 cursor-pointer hover:bg-lavender/30 ${
                            sections.includes(s.section_id) ? "bg-violet/10" : ""
                          }`}
                        >
                          <input
                            type="checkbox"
                            className="accent-violet mt-0.5"
                            checked={sections.includes(s.section_id)}
                            onChange={() => toggleSection(s.section_id)}
                          />
                          <span>
                            <span className="block text-sm text-plum">
                              {s.name}
                              <span className="ml-2 text-[10px] uppercase text-plum/40">{s.module_name}</span>
                            </span>
                            {s.description && <span className="block text-xs text-plum/50">{s.description}</span>}
                          </span>
                        </label>
                      ))}
                    </div>
                  )}

                  <div className="flex items-center justify-between mt-1.5">
                    <p className="text-xs text-plum/50">
                      {sections.length
                        ? `${sections.length} selected`
                        : "None selected: the core sections will be used."}
                    </p>
                    {!sectionQuery && hiddenCount > 0 && (
                      <button
                        type="button"
                        onClick={() => openPicker("all")}
                        className="text-xs font-semibold text-violet hover:underline"
                      >
                        View more ({hiddenCount})
                      </button>
                    )}
                  </div>
                </div>

                <SectionPickerModal
                  open={picker !== null}
                  title="All sections"
                  modules={pickerModules}
                  loading={pickerLoading}
                  error={pickerError}
                  onRetry={() => openPicker(picker)}
                  selected={sections}
                  confirmLabel="Apply"
                  onConfirm={(ids) =>
                    setSections(ids)
                  }
                  onClose={() => setPicker(null)}
                />

                <AddModuleModal
                  open={catalogOpen}
                  reportType={reportType}
                  onClose={() => setCatalogOpen(false)}
                  onAdd={async (added) => {
                    // Re-read the catalog so the added module is listed, then tick it.
                    const fresh = await getReportConfigSchema(reportType);
                    setSchema((prev) => ({ ...prev, ...fresh }));
                    setSections((prev) =>
                      prev.includes(added.section_id) ? prev : [...prev, added.section_id]
                    );
                  }}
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
                  <li>
                    <b>Sections:</b>{" "}
                    {sections.map((id) => sectionById[id]?.name || id).join(", ") ||
                      "core sections (none selected)"}
                  </li>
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
            {
              key: "include_sections",
              label: "Sections",
              render: (r) => (
                <span className="text-xs">
                  {(r.include_sections || []).length}
                  {r.sections_updated_at && r.completed_at && r.sections_updated_at > r.completed_at && (
                    <span className="block text-coral">changed — regenerate</span>
                  )}
                </span>
              ),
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
                  <Button variant="ghost" onClick={() => setSectionsReportId(r.report_id)}>
                    Sections
                  </Button>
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

      {sectionsReportId && (
        <ReportSectionsModal
          reportId={sectionsReportId}
          onClose={() => setSectionsReportId(null)}
          onChanged={refreshReports}
        />
      )}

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
