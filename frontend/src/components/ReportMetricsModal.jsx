import { useEffect, useState } from "react";
import Alert from "./Alert.jsx";
import DataTable from "./DataTable.jsx";
import EmptyState from "./EmptyState.jsx";
import LoadingSpinner from "./LoadingSpinner.jsx";
import Modal from "./Modal.jsx";
import { StatTile } from "./StatCard.jsx";
import { getReportMetrics } from "../api/reports.js";
import { humanize } from "../lib/labels.js";

const num = (v, unit = "") =>
  v === null || v === undefined ? "—" : `${v.toLocaleString(undefined, { maximumFractionDigits: 2 })}${unit}`;
const col = (key, label, unit) => ({ key, label, align: "right", render: (r) => num(r[key], unit) });
const name = (key, label) => ({ key, label, render: (r) => humanize(r[key]) });

const TABLES = [
  {
    key: "brand_metrics", title: "Brands", id: "brand",
    columns: [
      { key: "brand", label: "Brand" }, col("mentions", "Mentions"), col("share_of_voice_pct", "Share of voice", "%"),
      col("positive_pct", "Positive", "%"), col("negative_pct", "Negative", "%"), col("average_rating", "Avg. rating"),
    ],
  },
  {
    key: "topic_summary", title: "Topics", id: "theme",
    columns: [
      { key: "theme", label: "Topic" }, { key: "category", label: "Category" }, col("mentions", "Mentions"),
      col("share_pct", "Share", "%"), col("net_sentiment", "Net sentiment"),
    ],
  },
  {
    key: "complaint_summary", title: "Complaints", id: "category",
    columns: [name("category", "Complaint"), col("count", "Count"), col("share_of_complaints_pct", "Share", "%")],
  },
];

/** A report's key numbers as tiles and tables; everything else it stored is
 * under "All metrics". */
export default function ReportMetricsModal({ report, onClose }) {
  const [metrics, setMetrics] = useState(null);
  const [error, setError] = useState(null);
  const reportId = report.report_id;

  useEffect(() => {
    let cancelled = false;
    getReportMetrics(reportId)
      .then((m) => !cancelled && setMetrics(m))
      .catch((err) => !cancelled && setError(err.message));
    return () => { cancelled = true; };
  }, [reportId]);

  const coverage = metrics?.data_coverage;
  const sentiment = metrics?.sentiment_summary;
  const tiles = coverage && sentiment ? [
    ["Reviews", num(coverage.total_reviews)],
    ["Products", num(coverage.total_products)],
    ["Brands", num(coverage.brands)],
    ["Platforms", num(coverage.platforms)],
    ["Positive", num(sentiment.positive_pct, "%")],
    ["Negative", num(sentiment.negative_pct, "%")],
    ["Net sentiment", num(sentiment.net_sentiment)],
    ["Avg. rating", num(sentiment.average_rating)],
  ] : [];

  return (
    <Modal title={`${humanize(report.report_type)}: metrics`} subtitle={reportId} size="xl" onClose={onClose}>
      {error && <Alert tone="error">Could not load metrics: {error}</Alert>}
      {!metrics && !error && <LoadingSpinner label="Loading metrics…" />}
      {metrics && !metrics.metric_index && <EmptyState message="This report has no metrics yet." />}
      {metrics?.metric_index && (
        <>
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 mb-5">
            {tiles.map(([label, value]) => <StatTile key={label} label={label} value={value} />)}
          </div>
          {TABLES.filter((t) => metrics[t.key]?.length).map((t) => (
            <section key={t.key} className="mb-5">
              <h4 className="text-sm font-semibold text-plum mb-2">{t.title}</h4>
              <DataTable keyField={t.id} columns={t.columns} rows={metrics[t.key]} paginate={8} />
            </section>
          ))}
          <details className="rounded-xl border border-violet/20">
            <summary className="cursor-pointer select-none px-4 py-2.5 text-sm text-muted hover:text-plum">
              All metrics (raw data)
            </summary>
            <pre className="px-4 pb-4 text-xs text-plum/80 overflow-auto max-h-80">{JSON.stringify(metrics, null, 2)}</pre>
          </details>
        </>
      )}
    </Modal>
  );
}
