import { useCallback, useEffect, useState } from "react";
import PageHeader from "../components/PageHeader.jsx";
import Alert from "../components/Alert.jsx";
import Badge from "../components/Badge.jsx";
import Button from "../components/Button.jsx";
import Card from "../components/Card.jsx";
import DataTable from "../components/DataTable.jsx";
import DateTime from "../components/DateTime.jsx";
import EmptyState from "../components/EmptyState.jsx";
import LoadingSpinner from "../components/LoadingSpinner.jsx";
import { ChevronDownIcon } from "../components/icons.jsx";
import { Field, Select, TextInput } from "../components/inputs.jsx";
import { getReportConfigSchema } from "../api/reports.js";
import {
  uploadGuidanceDocument,
  listGuidanceDocuments,
  listGuidanceSpecs,
  getGuidanceSpec,
  approveGuidanceSpec,
  reembedGuidance,
} from "../api/guidance.js";
import { humanize } from "../lib/labels.js";

const DOCUMENT_COLUMNS = [
  { key: "filename", label: "Filename", className: "max-w-[320px] font-medium" },
  { key: "report_type", label: "Report type", render: (d) => humanize(d.report_type) },
  { key: "status", label: "Status", render: (d) => <Badge status={d.status} title={d.status === "failed" ? d.error : undefined} /> },
  { key: "created_at", label: "Uploaded", render: (d) => <DateTime value={d.created_at} /> },
];
const SECTION_COLUMNS = [
  { key: "name", label: "Section" },
  { key: "render_mode", label: "Render" },
  { key: "required", label: "Required", render: (s) => (s.required ? "Yes" : "No") },
  { key: "handler_id", label: "Handler" },
  { key: "repeat_over", label: "Repeat over" },
];
const KPI_COLUMNS = [
  { key: "name", label: "KPI" },
  { key: "formula", label: "Formula", className: "max-w-[360px]" },
  { key: "eligibility_rule", label: "Eligibility", className: "max-w-[280px]" },
];
const withIndex = (rows) => rows.map((r, i) => ({ ...r, _key: i }));

function reembedMessage(r) {
  if (r.dispatched) return "Re-embed backfill dispatched to a worker.";
  return `Re-embed: checked ${r.checked}, updated ${r.updated}` +
    (r.failed ? `, failed ${r.failed}` : "") +
    (r.error ? ` (${r.error})` : "");
}

function SpecRow({ spec, detail, open, onToggle, onApprove, approving }) {
  return (
    <div className="rounded-xl border border-violet/25 overflow-hidden">
      <div className="flex items-center justify-between gap-2 px-3 py-2.5 hover:bg-violet-50/60">
        <button
          type="button"
          aria-expanded={open}
          className="flex flex-wrap items-center gap-2 text-left flex-1 min-w-0 rounded focus:outline-none focus-visible:ring-2 focus-visible:ring-violet-500"
          onClick={onToggle}
        >
          <ChevronDownIcon className={`text-muted shrink-0 transition-transform ${open ? "" : "-rotate-90"}`} aria-hidden="true" />
          <span className="font-semibold text-sm text-plum truncate">{humanize(spec.report_type)} · v{spec.version}</span>
          <Badge status={spec.status} />
          <span className="text-xs text-muted">{spec.sections.length} sections · {spec.kpi_definitions.length} KPIs</span>
        </button>
        {spec.status === "draft" && (
          <Button size="sm" disabled={approving} onClick={onApprove}>{approving ? "Approving…" : "Approve"}</Button>
        )}
      </div>
      {open && (
        <div className="px-5 py-4 space-y-4 border-t border-violet/15">
          {!detail ? <LoadingSpinner label="Loading spec…" /> : (
            <>
              {detail.methodology_notes && <p className="text-sm text-muted">{detail.methodology_notes}</p>}
              {detail.sections.length > 0 && (
                <DataTable keyField="_key" columns={SECTION_COLUMNS} rows={withIndex(detail.sections)} />
              )}
              {detail.kpi_definitions.length > 0 && (
                <DataTable keyField="_key" columns={KPI_COLUMNS} rows={withIndex(detail.kpi_definitions)} />
              )}
            </>
          )}
        </div>
      )}
    </div>
  );
}

/**
 * Report Guidance Knowledge Base: upload a reference report/template so its
 * structure (sections, KPI definitions, methodology) can be drafted into a
 * spec and approved for reuse in generation -- a spec only ever says HOW to
 * report, never a source of facts (those still come only from scraped data).
 */
export default function ReportGuidance() {
  const [reportTypes, setReportTypes] = useState([]);
  const [reportType, setReportType] = useState("");
  const [tenantId, setTenantId] = useState("");
  const [projectId, setProjectId] = useState("");
  const [file, setFile] = useState(null);
  const [fileInputKey, setFileInputKey] = useState(0); // a new key empties the file input
  const [busy, setBusy] = useState(null); // "upload" | "reembed" | "refresh" | spec id being approved
  const [error, setError] = useState(null);
  const [notice, setNotice] = useState(null);

  const [documents, setDocuments] = useState(null);
  const [specs, setSpecs] = useState(null);
  const [openSpecId, setOpenSpecId] = useState(null);
  const [openSpec, setOpenSpec] = useState(null);

  const refresh = useCallback(async () => {
    const [docs, specList] = await Promise.all([listGuidanceDocuments(), listGuidanceSpecs()]);
    setDocuments(docs);
    setSpecs(specList);
  }, []);

  /** Runs one action, showing it as busy and any failure at the top. */
  const run = useCallback(async (key, action) => {
    setBusy(key);
    setError(null);
    try {
      await action();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(null);
    }
  }, []);

  useEffect(() => {
    getReportConfigSchema()
      .then((schema) => {
        const types = schema.report_types || [];
        setReportTypes(types);
        setReportType((prev) => prev || types[0] || "");
      })
      .catch((err) => setError(err.message));
    run("refresh", refresh);
  }, [refresh, run]);

  const onUpload = () => run("upload", async () => {
    await uploadGuidanceDocument(file, { reportType, tenantId: tenantId.trim(), projectId: projectId.trim() });
    setFile(null);
    setFileInputKey((k) => k + 1);
    await refresh();
  });

  const onReembed = () => run("reembed", async () => {
    setNotice(null);
    setNotice(reembedMessage(await reembedGuidance()));
  });

  const onApprove = (specId) => run(specId, async () => {
    await approveGuidanceSpec(specId);
    await refresh();
    if (openSpecId === specId) setOpenSpec(await getGuidanceSpec(specId));
  });

  async function toggleSpec(specId) {
    if (openSpecId === specId) {
      setOpenSpecId(null);
      return;
    }
    setOpenSpecId(specId);
    try {
      setOpenSpec(await getGuidanceSpec(specId));
    } catch (err) {
      setOpenSpecId(null);
      setError(err.message);
    }
  }

  const loadFailed = error && documents === null;

  return (
    <div>
      <PageHeader title="Report Guidance" description="Teach reports your preferred structure from a past report or template." />

      {error && <Alert tone="error" className="mb-4">{error}</Alert>}

      <Card
        title="Upload a reference report"
        subtitle="Its structure (sections, KPI definitions, methodology) is drafted into a spec you review and approve below. Numbers are never taken from it; those always come from scraped data."
        className="mb-4"
      >
        <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-x-4">
          <Field label="Report type" htmlFor="guidance-type" required>
            <Select id="guidance-type" value={reportType} onChange={(e) => setReportType(e.target.value)}>
              {reportTypes.map((t) => <option key={t} value={t}>{humanize(t)}</option>)}
            </Select>
          </Field>
          <Field label="Tenant (optional)" htmlFor="guidance-tenant" hint="Limits the spec to this tenant">
            <TextInput id="guidance-tenant" value={tenantId} onChange={(e) => setTenantId(e.target.value)} />
          </Field>
          <Field label="Project (optional)" htmlFor="guidance-project" hint="Limits the spec to this project">
            <TextInput id="guidance-project" value={projectId} onChange={(e) => setProjectId(e.target.value)} />
          </Field>
          <Field label="File" htmlFor="guidance-file" required hint=".pdf, .docx, .txt or .md">
            <TextInput
              key={fileInputKey}
              id="guidance-file"
              type="file"
              accept=".pdf,.docx,.txt,.md"
              className="!px-1.5 py-1 file:mr-2 file:h-[30px] file:px-3 file:rounded-md file:border-0 file:bg-violet-50 file:text-violet-700 file:text-xs file:font-semibold"
              onChange={(e) => setFile(e.target.files?.[0] || null)}
            />
          </Field>
        </div>
        <div className="flex justify-end">
          <Button disabled={!file || !reportType || busy === "upload"} onClick={onUpload}>
            {busy === "upload" ? "Uploading…" : "Upload & draft spec"}
          </Button>
        </div>
      </Card>

      <Card
        title="Uploaded documents"
        subtitle="Re-embed updates search vectors that are missing or were made with an older model. It never changes documents or specs."
        actions={
          <div className="flex gap-2">
            <Button variant="secondary" size="sm" disabled={busy === "reembed"} onClick={onReembed}>
              {busy === "reembed" ? "Re-embedding…" : "Re-embed guidance"}
            </Button>
            <Button variant="secondary" size="sm" disabled={busy === "refresh"} onClick={() => run("refresh", refresh)}>
              {busy === "refresh" ? "Refreshing…" : "Refresh"}
            </Button>
          </div>
        }
        className="mb-4"
      >
        {notice && <Alert className="mb-3">{notice}</Alert>}
        {!loadFailed && (
          <DataTable
            keyField="document_id"
            loading={documents === null}
            paginate={10}
            emptyMessage="No reference reports uploaded yet."
            columns={DOCUMENT_COLUMNS}
            rows={documents}
          />
        )}
      </Card>

      <Card
        title="Drafted & approved specs"
        subtitle="One approved spec applies per report type (and tenant/project): approving a new version replaces the previous one. Its required sections are never dropped from a matching report. Specs take effect only when the guidance_kb_enabled setting is on."
      >
        {!loadFailed && (specs === null ? (
          <LoadingSpinner label="Loading specs…" />
        ) : specs.length === 0 ? (
          <EmptyState message="No specs drafted yet. Upload a document above to create one." />
        ) : (
          <div className="space-y-2">
            {specs.map((s) => (
              <SpecRow
                key={s.spec_id}
                spec={s}
                open={openSpecId === s.spec_id}
                detail={openSpec?.spec_id === s.spec_id ? openSpec : null}
                onToggle={() => toggleSpec(s.spec_id)}
                onApprove={() => onApprove(s.spec_id)}
                approving={busy === s.spec_id}
              />
            ))}
          </div>
        ))}
      </Card>
    </div>
  );
}
