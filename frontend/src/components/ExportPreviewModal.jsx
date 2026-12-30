import { useEffect, useState } from "react";
import Button from "./Button.jsx";
import Modal from "./Modal.jsx";
import SegmentedControl from "./SegmentedControl.jsx";
import { exportDownloadUrl, getExportPreview } from "../api/jobs.js";
import { humanize } from "../lib/labels.js";

const ROWS = 50;

function formatBytes(n) {
  if (!n && n !== 0) return "";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

function cellText(v) {
  if (v === null || v === undefined) return "";
  return typeof v === "object" ? JSON.stringify(v) : String(v);
}

function SheetTable({ sheet }) {
  if (!sheet.columns.length) return <p className="text-sm text-muted py-8 text-center">This sheet is empty.</p>;
  return (
    <div className="overflow-auto border border-violet/15 rounded-xl bg-white max-h-full">
      <table className="text-xs text-plum border-collapse">
        <thead className="sticky top-0 z-10">
          <tr>
            <th className="bg-lilac px-2 py-2 text-right text-muted font-medium border-b border-violet/15">#</th>
            {sheet.columns.map((c, i) => (
              <th key={i} className="bg-lilac px-3 py-2 text-left font-semibold whitespace-nowrap border-b border-violet/15">
                {c}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {sheet.rows.map((row, r) => (
            <tr key={r} className="odd:bg-white even:bg-ivory/60 hover:bg-lavender/40">
              <td className="px-2 py-1.5 text-right text-muted tabular-nums border-b border-violet/10">{r + 1}</td>
              {sheet.columns.map((_, c) => {
                const t = cellText(row[c]);
                return (
                  <td key={c} className="px-3 py-1.5 border-b border-violet/10 max-w-[280px] truncate" title={t}>
                    {t}
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** Preview of one export file (first rows), with download. */
export default function ExportPreviewModal({ jobId, fileKey, fileName, onClose }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const [sheetIdx, setSheetIdx] = useState(0);

  useEffect(() => {
    let stale = false;
    setData(null);
    setError(null);
    setSheetIdx(0);
    getExportPreview(jobId, fileKey, ROWS)
      .then((d) => !stale && setData(d))
      .catch((e) => !stale && setError(e?.message || "Could not load the preview."));
    return () => { stale = true; };
  }, [jobId, fileKey]);

  const sheet = data?.type === "table" ? data.sheets[sheetIdx] : null;
  let summary = "";
  if (data?.type === "table" && sheet) summary = `Showing ${sheet.rows.length} of ${sheet.total} rows · ${sheet.columns.length} columns`;
  else if (data?.type === "json") summary = `Showing ${data.items.length} of ${data.total} record${data.total === 1 ? "" : "s"}`;
  else if (data?.type === "text") summary = `Showing ${data.lines.length} of ${data.total} lines`;

  return (
    <Modal
      title={fileName}
      subtitle={["File preview", summary, data ? formatBytes(data.size_bytes) : ""].filter(Boolean).join(" · ")}
      size="full"
      onClose={onClose}
      headerActions={<Button href={exportDownloadUrl(jobId, fileKey)} download>↓ Download</Button>}
      bodyClassName="flex flex-col"
    >
      {data?.type === "table" && data.sheets.length > 1 && (
        <div className="px-5 pt-3">
          <SegmentedControl
            label="Sheets"
            value={sheetIdx}
            onChange={setSheetIdx}
            options={data.sheets.map((s, i) => ({ value: i, label: `${humanize(s.name)} (${s.total})` }))}
          />
        </div>
      )}

      <div className="flex-1 min-h-0 p-5 pt-3 flex flex-col">
        {error ? (
          <div className="m-auto text-center">
            <p className="text-sm font-semibold text-plum">Preview not available</p>
            <p className="text-xs text-muted mt-1">{error}</p>
          </div>
        ) : !data ? (
          <div className="m-auto text-sm text-muted">Loading preview…</div>
        ) : data.type === "table" ? (
          sheet && <SheetTable sheet={sheet} />
        ) : data.type === "json" ? (
          <pre className="flex-1 overflow-auto rounded-xl border border-violet/15 bg-white p-4 text-xs text-plum/85">
            {JSON.stringify(data.total === 1 && data.items.length === 1 ? data.items[0] : data.items, null, 2)}
          </pre>
        ) : data.type === "text" ? (
          <pre className="flex-1 overflow-auto rounded-xl border border-violet/15 bg-white p-4 text-xs text-plum/85">
            {data.lines.join("\n")}
          </pre>
        ) : (
          <div className="m-auto text-center">
            <p className="text-sm font-semibold text-plum">No preview for this file</p>
            <p className="text-xs text-muted mt-1">{data.reason} — use Download instead.</p>
          </div>
        )}
      </div>
    </Modal>
  );
}
