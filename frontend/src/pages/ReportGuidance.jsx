import { useEffect, useState } from "react";
import PageHeader from "../components/PageHeader.jsx";
import Card from "../components/Card.jsx";
import Button from "../components/Button.jsx";
import Badge from "../components/Badge.jsx";
import LoadingSpinner from "../components/LoadingSpinner.jsx";
import { getReportConfigSchema } from "../api/reports.js";
import {
  uploadGuidanceDocument,
  listGuidanceDocuments,
  listGuidanceSpecs,
  getGuidanceSpec,
  approveGuidanceSpec,
  reembedGuidance,
} from "../api/guidance.js";

const inputCls =
  "w-full rounded-lg border border-violet/20 bg-white px-3 py-1.5 text-sm text-plum placeholder:text-plum/35 focus:outline-none focus:ring-2 focus:ring-violet/30";

function humanize(value) {
  return (value || "").replaceAll("_", " ").replace(/\b\w/g, (c) => c.toUpperCase());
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
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState(null);

  const [documents, setDocuments] = useState(null);
  const [specs, setSpecs] = useState(null);
  const [openSpecId, setOpenSpecId] = useState(null);
  const [openSpec, setOpenSpec] = useState(null);
  const [approving, setApproving] = useState(null);
  const [reembedding, setReembedding] = useState(false);
  const [reembedResult, setReembedResult] = useState(null);

  async function refresh() {
    const [docs, specList] = await Promise.all([listGuidanceDocuments(), listGuidanceSpecs()]);
    setDocuments(docs);
    setSpecs(specList);
  }

  useEffect(() => {
    getReportConfigSchema().then((schema) => {
      const types = schema.report_types || [];
      setReportTypes(types);
      setReportType((prev) => prev || types[0] || "");
    });
    refresh();
  }, []);

  async function onUpload() {
    if (!file || !reportType) return;
    setUploading(true);
    setError(null);
    try {
      await uploadGuidanceDocument(file, { reportType, tenantId: tenantId.trim(), projectId: projectId.trim() });
      setFile(null);
      await refresh();
    } catch (err) {
      setError(err.message);
    } finally {
      setUploading(false);
    }
  }

  async function toggleSpec(specId) {
    if (openSpecId === specId) {
      setOpenSpecId(null);
      return;
    }
    setOpenSpecId(specId);
    setOpenSpec(await getGuidanceSpec(specId));
  }

  async function onApprove(specId) {
    setApproving(specId);
    try {
      await approveGuidanceSpec(specId);
      await refresh();
      if (openSpecId === specId) setOpenSpec(await getGuidanceSpec(specId));
    } catch (err) {
      setError(err.message);
    } finally {
      setApproving(null);
    }
  }

  async function onReembed() {
    setReembedding(true);
    setReembedResult(null);
    try {
      setReembedResult(await reembedGuidance());
    } catch (err) {
      setError(err.message);
    } finally {
      setReembedding(false);
    }
  }

  return (
    <div>
      <PageHeader title="Report Guidance" breadcrumb="Workspace / Report Guidance" />

      <Card
        title="Upload a reference report"
        subtitle="A past report, template or style guide. Its structure (sections, KPI definitions, methodology) is drafted into a spec you review and approve below -- it is never a source of numbers, which always come from scraped data."
        className="mb-4"
      >
        <div className="grid grid-cols-1 sm:grid-cols-4 gap-3 items-end">
          <div className="sm:col-span-1">
            <label className="block text-xs font-medium text-plum mb-1">Report type *</label>
            <select className={inputCls} value={reportType} onChange={(e) => setReportType(e.target.value)}>
              {reportTypes.map((t) => (
                <option key={t} value={t}>{humanize(t)}</option>
              ))}
            </select>
          </div>
          <div>
            <label className="block text-xs font-medium text-plum mb-1">Tenant (optional)</label>
            <input className={inputCls} value={tenantId} onChange={(e) => setTenantId(e.target.value)} placeholder="scope only" />
          </div>
          <div>
            <label className="block text-xs font-medium text-plum mb-1">Project (optional)</label>
            <input className={inputCls} value={projectId} onChange={(e) => setProjectId(e.target.value)} placeholder="scope only" />
          </div>
          <div>
            <label className="block text-xs font-medium text-plum mb-1">File (.pdf, .docx, .txt, .md) *</label>
            <input
              type="file"
              accept=".pdf,.docx,.txt,.md"
              className={`${inputCls} py-1`}
              onChange={(e) => setFile(e.target.files?.[0] || null)}
            />
          </div>
        </div>
        <div className="flex items-center justify-between mt-3">
          {error && <p className="text-xs text-coral">{error}</p>}
          <Button className="ml-auto" disabled={!file || !reportType || uploading} onClick={onUpload}>
            {uploading ? "Uploading…" : "Upload & draft spec"}
          </Button>
        </div>
      </Card>

      <Card
        title="Uploaded documents"
        subtitle={
          reembedResult
            ? reembedResult.dispatched
              ? "Re-embed backfill dispatched to a worker."
              : `Re-embed: checked ${reembedResult.checked}, updated ${reembedResult.updated}` +
                (reembedResult.failed ? `, failed ${reembedResult.failed}` : "") +
                (reembedResult.error ? ` (${reembedResult.error})` : "")
            : "Embeds any chunk with no vector yet, or one from a model/dimensions you've since changed away from -- never touches documents or specs."
        }
        actions={
          <div className="flex gap-2">
            <Button variant="secondary" size="sm" disabled={reembedding} onClick={onReembed}>
              {reembedding ? "Re-embedding…" : "Re-embed guidance"}
            </Button>
            <Button variant="secondary" size="sm" onClick={refresh}>Refresh</Button>
          </div>
        }
        className="mb-4"
      >
        {documents === null ? (
          <LoadingSpinner label="Loading documents…" />
        ) : documents.length === 0 ? (
          <p className="text-sm text-plum/55">No reference reports uploaded yet.</p>
        ) : (
          <table className="w-full text-sm text-plum">
            <thead>
              <tr className="text-left text-xs text-plum/50">
                <th className="py-1.5 pr-3 font-medium">Filename</th>
                <th className="py-1.5 pr-3 font-medium">Report type</th>
                <th className="py-1.5 pr-3 font-medium">Status</th>
                <th className="py-1.5 pr-3 font-medium">Uploaded</th>
              </tr>
            </thead>
            <tbody>
              {documents.map((d) => (
                <tr key={d.document_id} className="border-t border-violet/10">
                  <td className="py-1.5 pr-3">{d.filename}</td>
                  <td className="py-1.5 pr-3">{humanize(d.report_type)}</td>
                  <td className="py-1.5 pr-3">
                    <Badge status={d.status} title={d.status === "failed" ? d.error : undefined} />
                  </td>
                  <td className="py-1.5 pr-3 text-xs text-plum/55">{new Date(d.created_at).toLocaleString()}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>

      <Card
        title="Drafted & approved specs"
        subtitle="Exactly one approved spec applies per report type (+ tenant/project): approving a new version deprecates the previous one. Required sections it names are never dropped from a matching report, and are enforced only once your deployment's guidance_kb_enabled setting is on."
      >
        {specs === null ? (
          <LoadingSpinner label="Loading specs…" />
        ) : specs.length === 0 ? (
          <p className="text-sm text-plum/55">No specs drafted yet -- upload a document above.</p>
        ) : (
          <div className="space-y-2">
            {specs.map((s) => (
              <div key={s.spec_id} className="rounded-xl border border-violet/15 bg-white">
                <div className="flex items-center justify-between gap-2 px-3 py-2">
                  <button
                    className="flex items-center gap-2 text-left flex-1 min-w-0"
                    onClick={() => toggleSpec(s.spec_id)}
                  >
                    <span className="font-semibold text-sm truncate">{humanize(s.report_type)} · v{s.version}</span>
                    <Badge status={s.status} />
                    <span className="text-xs text-plum/50">{s.sections.length} sections · {s.kpi_definitions.length} KPIs</span>
                  </button>
                  {s.status === "draft" && (
                    <Button size="sm" disabled={approving === s.spec_id} onClick={() => onApprove(s.spec_id)}>
                      {approving === s.spec_id ? "Approving…" : "Approve"}
                    </Button>
                  )}
                </div>
                {openSpecId === s.spec_id && openSpec && openSpec.spec_id === s.spec_id && (
                  <div className="px-3 pb-3 space-y-3 border-t border-violet/10 pt-2">
                    {openSpec.methodology_notes && (
                      <p className="text-xs text-plum/65">{openSpec.methodology_notes}</p>
                    )}
                    {openSpec.sections.length > 0 && (
                      <table className="w-full text-xs text-plum">
                        <thead>
                          <tr className="text-left text-plum/50">
                            <th className="py-1 pr-2 font-medium">Section</th>
                            <th className="py-1 pr-2 font-medium">Render</th>
                            <th className="py-1 pr-2 font-medium">Required</th>
                            <th className="py-1 pr-2 font-medium">Handler</th>
                            <th className="py-1 pr-2 font-medium">Repeat over</th>
                          </tr>
                        </thead>
                        <tbody>
                          {openSpec.sections.map((sec, i) => (
                            <tr key={i} className="border-t border-violet/10">
                              <td className="py-1 pr-2">{sec.name}</td>
                              <td className="py-1 pr-2">{sec.render_mode}</td>
                              <td className="py-1 pr-2">{sec.required ? "Yes" : "No"}</td>
                              <td className="py-1 pr-2">{sec.handler_id || "—"}</td>
                              <td className="py-1 pr-2">{sec.repeat_over || "—"}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    )}
                    {openSpec.kpi_definitions.length > 0 && (
                      <table className="w-full text-xs text-plum">
                        <thead>
                          <tr className="text-left text-plum/50">
                            <th className="py-1 pr-2 font-medium">KPI</th>
                            <th className="py-1 pr-2 font-medium">Formula</th>
                            <th className="py-1 pr-2 font-medium">Eligibility</th>
                          </tr>
                        </thead>
                        <tbody>
                          {openSpec.kpi_definitions.map((k, i) => (
                            <tr key={i} className="border-t border-violet/10">
                              <td className="py-1 pr-2">{k.name}</td>
                              <td className="py-1 pr-2">{k.formula}</td>
                              <td className="py-1 pr-2">{k.eligibility_rule || "—"}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    )}
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </Card>
    </div>
  );
}
