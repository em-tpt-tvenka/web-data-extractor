import { get, post } from "./client";

export const getJob = (jobId) => get(`/jobs/${jobId}`);
export const cancelJob = (jobId) => post(`/jobs/${jobId}/cancel`);
export const listJobs = (limit) => get(`/jobs${limit ? `?limit=${limit}` : ""}`);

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
