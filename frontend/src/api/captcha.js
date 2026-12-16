import { get, post } from "./client";

export const listPendingChallenges = (jobId) =>
  get(`/captcha/pending${jobId ? `?job_id=${encodeURIComponent(jobId)}` : ""}`);
export const getChallenge = (id) => get(`/captcha/${id}`);
export const resolveChallenge = (id, note) => post(`/captcha/${id}/resolve`, note ? { note } : {});
export const failChallenge = (id, note) => post(`/captcha/${id}/fail`, note ? { note } : {});

export const listAnomalies = (platform, status) => {
  const params = new URLSearchParams();
  if (platform) params.set("platform", platform);
  if (status) params.set("status", status);
  const qs = params.toString();
  return get(`/captcha/anomalies${qs ? `?${qs}` : ""}`);
};
export const acknowledgeAnomaly = (id) => post(`/captcha/anomalies/${id}/acknowledge`);
