import { get, post, postForm } from "./client";

// Report Guidance Knowledge Base: upload a reference report/template, review
// the spec drafted from it, and approve one version per (report_type,
// tenant, project) scope for use in report generation.
export const uploadGuidanceDocument = (file, { reportType, tenantId, projectId }) => {
  const formData = new FormData();
  formData.append("file", file);
  formData.append("report_type", reportType);
  if (tenantId) formData.append("tenant_id", tenantId);
  if (projectId) formData.append("project_id", projectId);
  return postForm("/reports/guidance/documents", formData);
};

const qs = (params) => {
  const entries = Object.entries(params).filter(([, v]) => v);
  return entries.length ? `?${new URLSearchParams(entries).toString()}` : "";
};

export const listGuidanceDocuments = (params = {}) => get(`/reports/guidance/documents${qs(params)}`);
export const getGuidanceDocument = (id) => get(`/reports/guidance/documents/${encodeURIComponent(id)}`);
export const listGuidanceSpecs = (params = {}) => get(`/reports/guidance/specs${qs(params)}`);
export const getGuidanceSpec = (id) => get(`/reports/guidance/specs/${encodeURIComponent(id)}`);
export const approveGuidanceSpec = (id) => post(`/reports/guidance/specs/${encodeURIComponent(id)}/approve`);

// Idempotent embedding backfill: embeds chunks with no embedding yet, or one
// stamped with a different model/dimensions than currently configured (e.g.
// after changing guidance_embedding_model). Safe to call repeatedly.
export const reembedGuidance = (params = {}) => post(`/reports/guidance/reembed${qs(params)}`);
