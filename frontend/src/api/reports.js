import { get, post, patch, put, del, downloadUrl } from "./client";

export const getReportConfigSchema = (reportType) =>
  get(`/reports/config-schema${reportType ? `?report_type=${encodeURIComponent(reportType)}` : ""}`);
export const getReportScopeOptions = () => get("/reports/scope-options");
export const createReport = (body) => post("/reports", body || {});
export const listReports = () => get("/reports");
export const getReport = (id) => get(`/reports/${id}`);
export const getReportInsights = (id) => get(`/reports/${id}/insights`);
export const getReportMetrics = (id) => get(`/reports/${id}/metrics`);
export const regenerateReport = (id) => post(`/reports/${id}/regenerate`);

// A report's own sections (persisted in report_section_configs).
export const getReportSections = (id) => get(`/reports/${id}/sections`);
export const addReportSections = (id, sectionIds) =>
  post(`/reports/${id}/sections`, { section_ids: sectionIds });
export const updateReportSection = (id, sectionId, body) =>
  patch(`/reports/${id}/sections/${encodeURIComponent(sectionId)}`, body);
export const removeReportSection = (id, sectionId) =>
  del(`/reports/${id}/sections/${encodeURIComponent(sectionId)}`);
export const reorderReportSections = (id, sectionIds) =>
  put(`/reports/${id}/sections/order`, { section_ids: sectionIds });

// Module / section catalog (report_modules / report_sections).
export const listReportModules = (params = "") => get(`/reports/modules${params}`);
export const listReportSections = (params = "") => get(`/reports/sections${params}`);

export const pdfDownloadUrl = (id) => downloadUrl(`/reports/${id}/download/pdf`);
export const excelDownloadUrl = (id) => downloadUrl(`/reports/${id}/download/excel`);
export const pptxDownloadUrl = (id) => downloadUrl(`/reports/${id}/download/pptx`);
// "+ Add module": build a module from a typed name + goal (preview), then save it.
export const buildCustomModule = (body) => post("/reports/library/build", body);
export const createCustomModule = (body) => post("/reports/library/create", body);
// New module ideas, grounded in the scraped data, for a report type or domain.
export const suggestModules = ({ reportType, domain, limit = 5 } = {}) => {
  const params = new URLSearchParams({ limit: String(limit) });
  if (reportType) params.set("report_type", reportType);
  else if (domain) params.set("domain", domain);
  return get(`/reports/library/suggestions?${params.toString()}`);
};
// Improvised variants of a module the user is already typing (same topic,
// sharper name/goal), grounded in the scraped data.
export const refineModuleName = (body) => post("/reports/library/suggestions/refine", body);
