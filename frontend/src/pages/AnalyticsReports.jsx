import { useEffect, useState } from "react";
import PageHeader from "../components/PageHeader.jsx";
import Card from "../components/Card.jsx";
import Button from "../components/Button.jsx";
import DataTable from "../components/DataTable.jsx";
import Badge from "../components/Badge.jsx";
import LoadingSpinner from "../components/LoadingSpinner.jsx";
import {
  getReportConfigSchema,
  createReport,
  listReports,
  getReportMetrics,
  pdfDownloadUrl,
  excelDownloadUrl,
  pptxDownloadUrl,
} from "../api/reports.js";

const AVAILABLE_FORMATS = ["pdf", "pptx"];

export default function AnalyticsReports() {
  const [schema, setSchema] = useState(null);
  const [reportType, setReportType] = useState("");
  const [outputFormats, setOutputFormats] = useState(AVAILABLE_FORMATS);
  const [generating, setGenerating] = useState(false);
  const [error, setError] = useState(null);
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
        setReportType(s.report_types?.[0] || "");
      })
      .catch(() => {});
    refreshReports();
  }, []);

  useEffect(() => {
    const unfinished = reports.filter((r) => r.status !== "completed" && r.status !== "failed");
    if (!unfinished.length) return;
    const t = setInterval(refreshReports, 4000);
    return () => clearInterval(t);
  }, [reports]);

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
      await createReport({ report_type: reportType, output_formats: outputFormats });
      refreshReports();
    } catch (err) {
      setError(err.message);
    } finally {
      setGenerating(false);
    }
  }

  function toggleFormat(fmt) {
    setOutputFormats((prev) => (prev.includes(fmt) ? prev.filter((f) => f !== fmt) : [...prev, fmt]));
  }

  return (
    <div>
      <PageHeader title="Analytics & Reports" breadcrumb="Workspace / Analytics & Reports" />

      <Card title="Generate a report" subtitle="Runs across all currently stored data" className="mb-6">
        {!schema ? (
          <LoadingSpinner label="Loading report options…" />
        ) : (
          <>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-6 mb-4">
              <div>
                <label className="block text-sm font-medium text-plum mb-1">Report type</label>
                <select
                  value={reportType}
                  onChange={(e) => setReportType(e.target.value)}
                  className="w-full rounded-lg border border-violet/25 bg-white px-3 py-2 text-sm capitalize"
                >
                  {schema.report_types.map((t) => (
                    <option key={t} value={t} className="capitalize">
                      {t.replaceAll("_", " ")}
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label className="block text-sm font-medium text-plum mb-1">Output formats</label>
                <div className="flex gap-4 pt-2">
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
              </div>
            </div>
            {error && <p className="text-sm text-coral mb-3">{error}</p>}
            <Button onClick={handleGenerate} disabled={generating}>
              {generating ? "Generating…" : "Generate report"}
            </Button>
          </>
        )}
      </Card>

      <Card title="Generated reports">
        <DataTable
          keyField="report_id"
          emptyMessage="No reports generated yet."
          columns={[
            { key: "report_type", label: "Type", render: (r) => <span className="capitalize">{(r.report_type || "").replaceAll("_", " ")}</span> },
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
              render: (r) => (r.created_at ? new Date(r.created_at).toLocaleString() : "—"),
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
        <Card key={reportId} title={`Metrics — ${reportId}`} className="mt-6">
          <pre className="text-xs bg-lilac/50 rounded-xl p-4 overflow-x-auto">
            {JSON.stringify(metrics, null, 2)}
          </pre>
        </Card>
      ))}
    </div>
  );
}
