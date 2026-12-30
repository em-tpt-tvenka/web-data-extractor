import { downloadUrl, get, post } from "./client";

export const getJob = (jobId) => get(`/jobs/${jobId}`);
export const cancelJob = (jobId) => post(`/jobs/${jobId}/cancel`);
export const listJobs = (limit) => get(`/jobs${limit ? `?limit=${limit}` : ""}`);
// A job's export files, by key from its `exports` (e.g. "json", "excel").
export const exportDownloadUrl = (jobId, key) =>
  downloadUrl(`/jobs/${encodeURIComponent(jobId)}/exports/${encodeURIComponent(key)}`);
export const getExportPreview = (jobId, key, rows = 50) =>
  get(`/jobs/${encodeURIComponent(jobId)}/exports/${encodeURIComponent(key)}/preview?rows=${rows}`);
// LLM sentiment progress for a scrape job; null when there is none yet
// (404: not enqueued, or the feature is off).
export const getJobSentiment = (jobId) =>
  get(`/jobs/${jobId}/sentiment`).catch((err) => {
    if (err.status === 404) return null;
    throw err;
  });

// Status filter on the Jobs Monitor: each option groups the raw job statuses it covers.
export const STATUS_GROUPS = [
  { key: "all", label: "All", statuses: null },
  { key: "active", label: "Active", statuses: ["pending", "queued", "running", "waiting_for_verification"] },
  { key: "running", label: "Running", statuses: ["running"] },
  { key: "completed", label: "Completed", statuses: ["completed"] },
  { key: "warnings", label: "With warnings", statuses: ["completed_with_warnings"] },
  { key: "failed", label: "Failed", statuses: ["failed", "access_restricted", "network_error"] },
  { key: "cancelled", label: "Cancelled", statuses: ["cancelled"] },
];

export const CANCELABLE_STATUSES = new Set([
  "pending",
  "queued",
  "running",
  "waiting_for_verification",
]);

export const TERMINAL_STATUSES = new Set([
  "completed",
  "completed_with_warnings",
  "access_restricted",
  "network_error",
  "failed",
  "cancelled",
]);
