import { useEffect, useState } from "react";
import Badge from "./Badge.jsx";
import Button from "./Button.jsx";
import ExportPreviewModal from "./ExportPreviewModal.jsx";
import LiveText from "./LiveText.jsx";
import { CloseButton } from "./Modal.jsx";
import { StatTile } from "./StatCard.jsx";
import { exportDownloadUrl, getJob, getJobSentiment, CANCELABLE_STATUSES } from "../api/jobs.js";
import { formatDuration, formatIST } from "../lib/formatTime.js";
import { jobWarnings } from "../lib/jobDetail.js";
import { platformLabel } from "../lib/labels.js";
import { useDialog } from "../lib/useDialog.js";

/** Job `exports` -> [{key, path}]; keys match the backend's
 * app/orchestrator/export_files.export_entries (e.g. "json", "excel"). */
function exportFiles(exportsValue) {
  if (!exportsValue) return [];
  const entries = Array.isArray(exportsValue)
    ? exportsValue.map((v, i) => [String(i), v])
    : Object.entries(exportsValue);
  const out = [];
  for (const [key, value] of entries) {
    if (typeof value === "string" && value) out.push({ key, path: value });
    else if (Array.isArray(value)) {
      value.forEach((v, i) => typeof v === "string" && v && out.push({ key: `${key}-${i}`, path: v }));
    }
  }
  return out;
}

const fileNameOf = (p) => p.split(/[\\/]/).pop();

function CopyButton({ text, label = "Copy" }) {
  const [copied, setCopied] = useState(false);
  async function copy() {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      /* clipboard blocked: nothing to do */
    }
  }
  return (
    <button
      type="button"
      onClick={copy}
      className="text-xs font-semibold text-violet-600 hover:text-plum px-2 py-1 rounded-md hover:bg-lavender/60 focus:outline-none focus-visible:ring-2 focus-visible:ring-violet/50"
    >
      {copied ? "Copied" : label}
    </button>
  );
}

function Section({ title, children, right }) {
  return (
    <section className="mt-5">
      <div className="flex items-center justify-between mb-2">
        <h4 className="text-sm font-semibold text-plum">{title}</h4>
        {right}
      </div>
      {children}
    </section>
  );
}

const SENTIMENT_COUNT_LABELS = {
  selected: "Reviews in scope", llm_ok: "Analysed by LLM", cache_hits: "Reused (cache)",
  rule_based: "Rule-based", unchanged: "Unchanged (skipped)", llm_failed: "Failed",
};

export default function JobDetailsDrawer({ job, onClose, onCancel, cancelling }) {
  const [full, setFull] = useState(null);
  const [sentiment, setSentiment] = useState(null);
  const [preview, setPreview] = useState(null); // {key, path} of the file being previewed
  const jobId = job?.job_id;
  const status = job?.status;
  // Esc closes the file preview first (it is the topmost dialog), then the drawer.
  const panelRef = useDialog(Boolean(jobId), onClose);

  // Full record (exports etc.) + sentiment progress; refreshed when the
  // job's status changes while the panel is open.
  useEffect(() => {
    if (!jobId) return undefined;
    let stale = false;
    getJob(jobId).then((d) => !stale && setFull(d)).catch(() => {});
    getJobSentiment(jobId).then((d) => !stale && setSentiment(d)).catch(() => {});
    return () => { stale = true; };
  }, [jobId, status]);

  useEffect(() => {
    setFull(null);
    setSentiment(null);
    setPreview(null);
  }, [jobId]);

  if (!job) return null;
  const d = { ...job, ...(full || {}) };
  const warnings = jobWarnings(d);
  const files = exportFiles(d.exports);
  const active = CANCELABLE_STATUSES.has(d.status);
  const meta = d.execution_meta;

  return (
    <div className="fixed inset-0 z-[920] flex justify-end" role="dialog" aria-modal="true" aria-labelledby="job-drawer-title">
      <div className="absolute inset-0 bg-plum/25 backdrop-blur-[1px]" onClick={onClose} aria-hidden="true" />
      <aside ref={panelRef} tabIndex={-1} className="focus:outline-none relative w-full max-w-xl h-full bg-ivory shadow-2xl border-l border-violet/20 flex flex-col animate-[slideIn_.18s_ease-out]">
        <header className="px-6 pt-5 pb-4 border-b border-violet/15">
          <div className="flex items-start justify-between gap-3">
            <div className="min-w-0">
              <div className="text-xs font-medium text-muted">{platformLabel(d.platform)} extraction</div>
              <h3 id="job-drawer-title" className="text-xl font-semibold text-plum mt-0.5 break-words">
                {d.label || d.job_id}
              </h3>
              <div className="mt-2 flex items-center gap-2 flex-wrap">
                <Badge status={d.status} />
                {d.recovery_count > 0 && (
                  <span className="text-xs font-medium px-2 py-0.5 rounded-full bg-amber-100 text-amber-700">
                    Auto-recovered ×{d.recovery_count}
                  </span>
                )}
              </div>
            </div>
            <CloseButton label="Close details" onClick={onClose} />
          </div>
          <div className="mt-3 flex items-center gap-2 rounded-lg bg-lilac/70 px-3 py-1.5">
            <span className="text-xs text-muted shrink-0">Job ID</span>
            <code className="text-xs text-plum truncate flex-1">{d.job_id}</code>
            <CopyButton text={d.job_id} />
          </div>
        </header>

        <div className="flex-1 overflow-y-auto px-6 pb-6">
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 mt-5">
            <StatTile label="Products" value={d.products_scraped ?? 0} />
            <StatTile label="Records" value={d.records_written ?? 0} />
            <StatTile label={active ? "Running for" : "Duration"} value={<LiveText live={active} render={() => formatDuration(d.started_at || d.created_at, d.finished_at)} />} />
            <StatTile label="Warnings" value={warnings.length} tone={warnings.length ? "text-amber-700" : "text-plum"} />
          </div>

          {d.error && (
            <Section title="Error" right={<CopyButton text={d.error} />}>
              <div className="rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800 whitespace-pre-wrap break-words">
                {d.error}
              </div>
            </Section>
          )}

          <Section title="Timeline">
            <ol className="relative border-l-2 border-violet/20 ml-1.5 space-y-3">
              {[
                ["Created", d.created_at],
                ["Started", d.started_at],
                [d.status === "cancelled" ? "Cancelled" : "Finished", d.finished_at],
              ].map(([label, ts]) => (
                <li key={label} className="pl-4 relative">
                  <span className={`absolute -left-[7px] top-1.5 w-3 h-3 rounded-full border-2 border-ivory ${ts ? "bg-violet" : "bg-plum/15"}`} />
                  <div className="text-xs text-muted">{label}</div>
                  <div className={`text-sm ${ts ? "text-plum font-medium" : "text-muted"}`}>
                    {ts ? formatIST(ts) : active && label !== "Created" ? "In progress…" : "—"}
                  </div>
                </li>
              ))}
            </ol>
          </Section>

          {warnings.length > 0 && (
            <Section title={`Warnings (${warnings.length})`}>
              <ul className="space-y-1.5">
                {warnings.map((w, i) => (
                  <li key={i} className="text-sm text-amber-800 bg-amber-50 border border-amber-200 rounded-lg px-3 py-2 break-words">
                    {w}
                  </li>
                ))}
              </ul>
            </Section>
          )}

          {sentiment && (
            <Section title="LLM sentiment analysis" right={<Badge status={sentiment.status} />}>
              <div className="grid grid-cols-2 sm:grid-cols-3 gap-2">
                {Object.entries(SENTIMENT_COUNT_LABELS).map(([k, label]) => (
                  <div key={k} className="rounded-lg border border-violet/15 px-3 py-2">
                    <div className="text-xs text-muted">{label}</div>
                    <div className={`text-sm font-semibold ${k === "llm_failed" && sentiment.counts?.[k] ? "text-red-700" : "text-plum"}`}>
                      {sentiment.counts?.[k] ?? 0}
                    </div>
                  </div>
                ))}
              </div>
              {sentiment.error && <p className="text-xs text-muted mt-2">{sentiment.error}</p>}
            </Section>
          )}

          {files.length > 0 && (
            <Section title="Output files">
              <ul className="space-y-1.5">
                {files.map((f) => (
                  <li key={f.key} className="flex items-center gap-2 rounded-lg border border-violet/15 px-3 py-2">
                    <span className="text-[10px] font-bold uppercase rounded bg-violet/15 text-plum px-1.5 py-0.5">
                      {(f.path.split(".").pop() || "file").slice(0, 4)}
                    </span>
                    <span className="text-sm text-plum truncate flex-1" title={fileNameOf(f.path)}>{fileNameOf(f.path)}</span>
                    <Button variant="ghost" size="sm" onClick={() => setPreview(f)}>Preview</Button>
                    <Button size="sm" href={exportDownloadUrl(d.job_id, f.key)} download>Download</Button>
                  </li>
                ))}
              </ul>
            </Section>
          )}

          {meta && Object.keys(meta).length > 0 && (
            <Section title="Technical details" right={<CopyButton text={JSON.stringify(meta, null, 2)} label="Copy JSON" />}>
              <details className="rounded-xl border border-violet/15 bg-white/60">
                <summary className="cursor-pointer select-none px-4 py-2.5 text-sm text-plum/70 hover:text-plum">
                  Run metadata (performance, storage, retries)
                </summary>
                <pre className="px-4 pb-4 text-xs text-plum/80 overflow-x-auto max-h-80">{JSON.stringify(meta, null, 2)}</pre>
              </details>
            </Section>
          )}
        </div>

        <footer className="px-6 py-4 border-t border-violet/15 flex items-center justify-end gap-2 bg-ivory">
          {active && (
            <Button variant="danger" disabled={cancelling} onClick={() => onCancel(d.job_id)}>
              {cancelling ? "Cancelling…" : "Cancel job"}
            </Button>
          )}
          <Button variant="secondary" onClick={onClose}>Close</Button>
        </footer>
      </aside>
      {preview && (
        <ExportPreviewModal
          jobId={d.job_id}
          fileKey={preview.key}
          fileName={fileNameOf(preview.path)}
          onClose={() => setPreview(null)}
        />
      )}
    </div>
  );
}
