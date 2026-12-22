import { get, post } from "./client";

export const listPendingChallenges = (jobId) =>
  get(`/captcha/pending${jobId ? `?job_id=${encodeURIComponent(jobId)}` : ""}`);
export const listChallengeHistory = (limit) =>
  get(`/captcha/history${limit ? `?limit=${limit}` : ""}`);
export const getChallenge = (id) => get(`/captcha/${id}`);
export const resolveChallenge = (id, note) => post(`/captcha/${id}/resolve`, note ? { note } : {});
export const failChallenge = (id, note) => post(`/captcha/${id}/fail`, note ? { note } : {});

export const getInstagramLoginStatus = () => get(`/captcha/instagram/login/status`);
export const startInstagramLogin = () => post(`/captcha/instagram/login`);

export const getAmazonLoginStatus = () => get(`/captcha/amazon/login/status`);
export const startAmazonLogin = (marketplace) =>
  post(`/captcha/amazon/login`, marketplace ? { marketplace } : {});

export const getAlibabaVerifyStatus = () => get(`/captcha/alibaba/verify/status`);
export const startAlibabaVerify = () => post(`/captcha/alibaba/verify`);

export const getSamsungVerifyStatus = () => get(`/captcha/samsung/verify/status`);
export const startSamsungVerify = () => post(`/captcha/samsung/verify`);

export const getTwitterLoginStatus = () => get(`/captcha/twitter/login/status`);
export const startTwitterLogin = () => post(`/captcha/twitter/login`);

export const listAnomalies = (platform, status) => {
  const params = new URLSearchParams();
  if (platform) params.set("platform", platform);
  if (status) params.set("status", status);
  const qs = params.toString();
  return get(`/captcha/anomalies${qs ? `?${qs}` : ""}`);
};
export const acknowledgeAnomaly = (id) => post(`/captcha/anomalies/${id}/acknowledge`);
