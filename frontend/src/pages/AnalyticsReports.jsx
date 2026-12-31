import { Fragment, useCallback, useEffect, useMemo, useState } from "react";
import PageLayout from "../components/PageLayout.jsx";
import Alert from "../components/Alert.jsx";
import Card from "../components/Card.jsx";
import Button from "../components/Button.jsx";
import Badge from "../components/Badge.jsx";
import DataTable from "../components/DataTable.jsx";
import DateTime from "../components/DateTime.jsx";
import DownloadButton from "../components/DownloadButton.jsx";
import LoadingSpinner from "../components/LoadingSpinner.jsx";
import WizardSteps, { StepIndicator } from "../components/WizardSteps.jsx";
import MultiSelectPicker from "../components/MultiSelectPicker.jsx";
import ModuleSectionGroups from "../components/ModuleSectionGroups.jsx";
import ReportMetricsModal from "../components/ReportMetricsModal.jsx";
import ReportSectionsModal from "../components/ReportSectionsModal.jsx";
import AddModuleModal from "../components/AddModuleModal.jsx";
import { PlusCircleIcon } from "../components/icons.jsx";
import { CheckboxChips, Field } from "../components/inputs.jsx";
import Select from "../components/Select.jsx";
import { humanize, platformLabel } from "../lib/labels.js";
import { usePolledState, usePolling } from "../lib/usePolling.js";
import {
  getReportConfigSchema,
  getReportScopeOptions,
  createReport,
  listReports,
  pdfDownloadUrl,
  excelDownloadUrl,
  pptxDownloadUrl,
} from "../api/reports.js";
import { ECOMMERCE_PLATFORMS, SOCIAL_PLATFORMS } from "../api/platforms.js";

const FORMATS = [
  { value: "pdf", label: "PDF" },
  { value: "pptx", label: "PowerPoint" },
  { value: "xlsx", label: "Excel" },
];
const STEPS = ["Report type", "Scope", "Modules", "Data source", "Formats", "Review"];

// The API returns statuses in upper case ("COMPLETED").
const FINISHED = new Set(["completed", "partially_completed", "failed", "cancelled"]);
const isFinished = (report) => FINISHED.has((report.status || "").toLowerCase());

const DOWNLOADS = [
  { key: "pdf", label: "PDF", url: pdfDownloadUrl },
  { key: "excel", label: "Excel", url: excelDownloadUrl },
  { key: "pptx", label: "PPT", url: pptxDownloadUrl },
];

function statusDetail(r) {
  const items = [];
  if (r.error) items.push({ label: "error", text: r.error });
  for (const [section, reason] of Object.entries(r.unsupported_sections || {})) {
    items.push({ label: section.replaceAll("_", " "), text: reason });
  }
  return items.length ? items : undefined;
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
  const [outputFormats, setOutputFormats] = useState(["pdf", "pptx"]);

  const [generating, setGenerating] = useState(false);
  const [error, setError] = useState(null);
  const [submitted, setSubmitted] = useState(false);
  const [reports, setReports] = usePolledState(null);
  const [reportsError, setReportsError] = useState(null);
  const [downloadError, setDownloadError] = useState(null);
  const [metricsReport, setMetricsReport] = useState(null);
  const [sectionsReportId, setSectionsReportId] = useState(null);
  const [catalogOpen, setCatalogOpen] = useState(false);
  // After "Add module": the new module (its section is opened) and a note
  // saying which section it went into.
  const [revealSectionId, setRevealSectionId] = useState(null);
  const [addedNote, setAddedNote] = useState(null);

  const refreshReports = useCallback(async () => {
    try {
      setReports((await listReports()).reports || []);
      setReportsError(null);
    } catch (err) {
      setReportsError(err.message);
    }
  }, [setReports]);

  useEffect(() => {
    getReportConfigSchema()
      .then((s) => {
        setSchema(s);
        setReportType(s.report_types?.[0] || "");
      })
      .catch((err) => setSchemaError(err.message));
    getReportScopeOptions().then(setScopeOptions).catch(() => setScopeOptions(null));
    refreshReports();
  }, [refreshReports]);

  // Only while a report is still being generated.
  usePolling(refreshReports, 4000, { enabled: (reports || []).some((r) => !isFinished(r)), immediate: false });

  function handleReportTypeChange(value) {
    setReportType(value);
    // Keep only chosen sections the new report type can use.
    const usable = new Set(modulesForType(schema, value).flatMap((m) => m.sections.map((s) => s.section_id)));
    setSections((prev) => prev.filter((id) => usable.has(id)));
  }

  const platformOptions = useMemo(() => {
    const fromData = scopeOptions?.platforms || [];
    const fallback = [...ECOMMERCE_PLATFORMS, ...SOCIAL_PLATFORMS];
    const all = fromData.length ? fromData : fallback;
    return all.map((p) => ({ value: p, label: platformLabel(p) }));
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

  const isPricing = schema?.report_type_domains?.[reportType] === "pricing";

  return (
    <PageLayout title="Analytics & Reports" description="Turn collected data into PDF, PowerPoint and Excel reports.">
      <div className="-mt-5 shrink-0">
        {/* The top of the "Create a new report" card. It stays in view while the
            form scrolls under it, and leaves together with the form; its own background covers the
            page's top margin, so nothing shows above it. */}
        <div className="sticky top-0 z-20 pt-5 bg-lilac">
          <div className="bg-white rounded-t-2xl border border-violet/20 px-5 pt-5 pb-3">
            <h3 className="text-base font-semibold text-plum">Create a new report</h3>
            {schema && !submitted && (
              <div className="mt-4"><StepIndicator steps={STEPS} step={step} onStepChange={setStep} /></div>
            )}
          </div>
        </div>
        <Card className="rounded-t-none border-t-0">
          {schemaError && !schema ? (
            <Alert tone="error">Could not load report options: {schemaError}</Alert>
          ) : !schema ? (
            <LoadingSpinner label="Loading report options…" />
          ) : submitted ? (
            <Alert tone="success" action={<Button size="sm" onClick={startAnother}>Create another report</Button>}>
              Report queued. It appears under "Generated reports" below, and is ready to download once it is completed.
            </Alert>
          ) : (
            <WizardSteps
              steps={STEPS}
              step={step}
              onStepChange={setStep}
              onFinish={handleGenerate}
              finishLabel="Generate report"
              busy={generating}
              nextDisabled={step >= 5 && outputFormats.length === 0}
            >
              {step === 1 && (
                <>
                  <Field
                    label="Report type"
                    htmlFor="report-type"
                    className="max-w-xl"
                    hint={isPricing
                      ? "Compares price, discount, availability and seller data across platforms. It does not include review or sentiment analytics."
                      : "Review and sentiment analytics across marketplace reviews."}
                  >
                    <Select id="report-type" className="w-full sm:w-auto sm:min-w-[16rem] sm:max-w-full" value={reportType} onChange={(e) => handleReportTypeChange(e.target.value)}>
                      {schema.report_types.map((t) => <option key={t} value={t}>{humanize(t)}</option>)}
                    </Select>
                  </Field>
                </>
              )}

              {step === 2 && (
                <>
                  <p className="text-xs text-muted mb-4">
                    Leave a field empty to include everything currently stored for that dimension.
                  </p>
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-x-5">
                    <MultiSelectPicker label="Products" options={productOptions} value={products} onChange={setProducts} previewLimit={10} selectedFirst />
                    <MultiSelectPicker label="Brands" options={brandOptions} value={brands} onChange={setBrands} previewLimit={10} selectedFirst />
                    <MultiSelectPicker label="Platforms" options={platformOptions} value={platforms} onChange={setPlatforms} selectedFirst />
                    <MultiSelectPicker label="Sellers" options={sellerOptions} value={sellers} onChange={setSellers} previewLimit={10} selectedFirst />
                  </div>
                  {categoryOptions.length > 0 && (
                    <MultiSelectPicker label="Categories" options={categoryOptions} value={categories} onChange={setCategories} previewLimit={10} selectedFirst />
                  )}
                </>
              )}

              {step === 3 && (
                <>
                  <div className="mb-3">
                    <div className="flex items-end justify-between gap-3 mb-1">
                      <div>
                        <p className="text-sm font-medium text-plum">
                          {isPricing ? "Pricing / availability / seller sections" : "Report sections"}
                        </p>
                        <p className="text-xs text-muted">
                          Open a category to see its sections. Tick a category to include all of its sections,
                          then untick any you don't want, or Add module to create the analysis you need.
                        </p>
                      </div>
                      <div className="flex gap-2 shrink-0">
                        <Button onClick={() => setCatalogOpen(true)}>
                          <PlusCircleIcon /> Add module
                        </Button>
                      </div>
                    </div>

                    {allTypeSections.length === 0 ? (
                      <p className="text-xs text-muted px-1 py-2">
                        No sections are configured for this report type.
                      </p>
                    ) : (
                      <ModuleSectionGroups
                        modules={typeModules}
                        selected={sections}
                        onChange={setSections}
                        revealSectionId={revealSectionId}
                      />
                    )}
                    {addedNote && <p className="text-xs text-emerald-700 mt-1.5">{addedNote}</p>}

                    <p className="text-xs text-muted mt-1.5">
                      {sections.length
                        ? `${sections.length} selected`
                        : "None selected: the core sections will be used."}
                    </p>
                  </div>

                  <AddModuleModal
                    open={catalogOpen}
                    reportType={reportType}
                    onClose={() => setCatalogOpen(false)}
                    onAdd={async (added) => {
                      // Re-read the catalog so the added module is listed, then tick it
                      // and open the section it was put in.
                      const fresh = await getReportConfigSchema(reportType);
                      setSchema((prev) => ({ ...prev, ...fresh }));
                      setSections((prev) =>
                        prev.includes(added.section_id) ? prev : [...prev, added.section_id]
                      );
                      setRevealSectionId(added.section_id);
                      const where = added.placement?.name;
                      setAddedNote(
                        where
                          ? `Added “${added.name}” to ${added.new_section ? "the new" : "the"} ${where} section.`
                          : `Added “${added.name}”.`
                      );
                    }}
                  />
                </>
              )}

              {step === 4 && (
                <>
                  <div className="space-y-2 max-w-xl">
                    <label className="flex items-center gap-3 p-3 rounded-xl border border-violet-500 bg-violet-50 text-sm font-medium text-plum">
                      <input type="radio" checked readOnly className="accent-violet-600" />
                      Use existing data
                    </label>
                    {["Refresh scraped data before generating", "Fill missing data only"].map((label) => (
                      <label key={label} className="flex items-center gap-3 p-3 rounded-xl border border-violet/20 text-sm text-muted cursor-not-allowed">
                        <input type="radio" disabled />
                        <span className="flex-1">{label}</span>
                        <Badge>Coming soon</Badge>
                      </label>
                    ))}
                  </div>
                </>
              )}

              {step === 5 && (
                <>
                  <CheckboxChips label="Output formats" options={FORMATS} value={outputFormats} onChange={setOutputFormats} />
                  {outputFormats.length === 0 && <p className="text-xs text-coral-600 mt-2">Choose at least one format.</p>}
                </>
              )}

              {step === 6 && (
                <>
                  <dl className="grid grid-cols-1 sm:grid-cols-[150px_1fr] gap-x-4 gap-y-2 text-sm">
                    {[
                      ["Report type", humanize(reportType)],
                      ["Products", products.length || "All"],
                      ["Brands", brands.join(", ") || "All"],
                      ["Platforms", platforms.map(platformLabel).join(", ") || "All"],
                      ["Sellers", sellers.length || "All"],
                      ["Categories", categories.join(", ") || "All"],
                      ["Sections", sections.map((id) => sectionById[id]?.name || id).join(", ") || "Core sections (none selected)"],
                      ["Data source", "Existing data"],
                      ["Output formats", FORMATS.filter((f) => outputFormats.includes(f.value)).map((f) => f.label).join(", ")],
                    ].map(([label, value]) => (
                      <Fragment key={label}>
                        <dt className="text-muted">{label}</dt>
                        <dd className="text-plum font-medium mb-1 sm:mb-0">{value}</dd>
                      </Fragment>
                    ))}
                  </dl>
                  {error && <Alert tone="error" className="mt-4">Could not start the report: {error}</Alert>}
                </>
              )}
            </WizardSteps>
          )}
        </Card>
      </div>

      {/* Never taller than the page, so its title and column names always stay
          in view and only the rows scroll. */}
      <Card title="Generated reports" className="flex flex-col shrink-0 max-h-[max(20rem,calc(100%-1.25rem))]">
        {reportsError && <Alert tone="error" className="mb-3">Could not load reports: {reportsError}</Alert>}
        {downloadError && <Alert tone="error" className="mb-3">Could not download the file: {downloadError}</Alert>}
        {(reports || !reportsError) && <DataTable
          keyField="report_id"
          loading={!reports}
          paginate={10}
          emptyMessage="No reports generated yet."
          columns={[
            { key: "report_type", label: "Type", render: (r) => <span>{humanize(r.report_type)}</span> },
            {
              key: "status",
              label: "Status",
              render: (r) => <Badge status={r.status} title={statusDetail(r)} />,
            },
            {
              key: "include_sections",
              label: "Sections",
              render: (r) => (
                <span className="text-xs">
                  {(r.include_sections || []).length}
                  {r.sections_updated_at && r.completed_at && r.sections_updated_at > r.completed_at && (
                    <span className="block text-coral-600">changed — regenerate</span>
                  )}
                </span>
              ),
            },
            { key: "insight_count", label: "Insights" },
            {
              key: "created_at",
              label: "Created",
              render: (r) => <DateTime value={r.created_at} />,
            },
            {
              key: "actions",
              label: "",
              render: (r) => (
                <div className="flex gap-1.5 justify-end">
                  {DOWNLOADS.filter((f) => r.artifacts?.[f.key]).map((f) => (
                    <DownloadButton key={f.key} url={f.url(r.report_id)} onError={setDownloadError}>{f.label}</DownloadButton>
                  ))}
                  <Button size="sm" variant="ghost" onClick={() => setSectionsReportId(r.report_id)}>Sections</Button>
                  <Button size="sm" variant="ghost" onClick={() => setMetricsReport(r)}>Metrics</Button>
                </div>
              ),
            },
          ]}
          rows={reports}
        />}
      </Card>

      {sectionsReportId && (
        <ReportSectionsModal
          reportId={sectionsReportId}
          onClose={() => setSectionsReportId(null)}
          onChanged={refreshReports}
        />
      )}

      {metricsReport && <ReportMetricsModal report={metricsReport} onClose={() => setMetricsReport(null)} />}
    </PageLayout>
  );
}
