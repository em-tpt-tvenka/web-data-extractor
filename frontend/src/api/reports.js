import { get, post, downloadUrl } from "./client";

export const getReportConfigSchema = () => get("/reports/config-schema");
export const getReportScopeOptions = () => get("/reports/scope-options");
export const createReport = (body) => post("/reports", body || {});
export const listReports = () => get("/reports");
export const getReport = (id) => get(`/reports/${id}`);
export const getReportInsights = (id) => get(`/reports/${id}/insights`);
export const getReportMetrics = (id) => get(`/reports/${id}/metrics`);
export const regenerateReport = (id) => post(`/reports/${id}/regenerate`);

export const pdfDownloadUrl = (id) => downloadUrl(`/reports/${id}/download/pdf`);
export const excelDownloadUrl = (id) => downloadUrl(`/reports/${id}/download/excel`);
export const pptxDownloadUrl = (id) => downloadUrl(`/reports/${id}/download/pptx`);
