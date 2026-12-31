import { TERMINAL_STATUSES } from "../api/jobs.js";
import { toUTCDate } from "./formatTime.js";
import { interventionTypeLabel } from "./interventionLabels.js";
import { humanize, platformLabel } from "./labels.js";

// Turns the app's own lists (paused jobs, anomalies, jobs, reports, guidance
// documents) into one notification shape:
// { id, kind, title, detail, status, at, to, actionNeeded?, acknowledged? }
// Job, report and guidance ids include the status, so a failed job that is
// retried and completes notifies again.

export const NOTIFICATION_KINDS = [
  { value: "action", label: "Action needed" },
  { value: "anomaly", label: "Anomalies" },
  { value: "job", label: "Jobs" },
  { value: "report", label: "Reports" },
  { value: "guidance", label: "Guidance" },
];

const JOB_OUTCOMES = {
  completed: "job completed",
  completed_with_warnings: "job completed with warnings",
  failed: "job failed",
  access_restricted: "job stopped, access restricted",
  network_error: "job stopped, network error",
  cancelled: "job cancelled",
};
const REPORT_OUTCOMES = {
  completed: "report is ready",
  partially_completed: "report is partly ready",
  failed: "report failed",
};
const GUIDANCE_OUTCOMES = {
  ready: "Guidance document is ready",
  failed: "Guidance document failed",
};

const joined = (...parts) => parts.filter(Boolean).join(" · ");

export function timeOf(notification) {
  return (notification.at && toUTCDate(notification.at).getTime()) || 0;
}

const fromIntervention = (c) => ({
  id: `action:${c.challenge_id}`,
  kind: "action",
  title: `${platformLabel(c.platform)}: ${interventionTypeLabel(c.challenge_type)}`,
  status: c.state,
  at: c.detected_at,
  to: "/captcha",
  actionNeeded: true,
});

const fromAnomaly = (a) => ({
  id: `anomaly:${a.event_id}`,
  kind: "anomaly",
  title: `${platformLabel(a.platform)}: ${humanize(a.anomaly_type)}`,
  detail: a.evidence,
  status: a.severity,
  at: a.created_at,
  to: "/captcha",
  acknowledged: a.status !== "open",
});

const fromJob = (j) => ({
  id: `job:${j.job_id}:${j.status}`,
  kind: "job",
  title: `${platformLabel(j.platform)}: ${JOB_OUTCOMES[j.status] || humanize(j.status)}`,
  // A completed job can still carry the message of an earlier recovery.
  detail: joined(
    j.label === j.platform ? null : j.label,
    j.status.startsWith("completed") ? `${j.records_written || 0} records saved` : j.error,
  ),
  status: j.status,
  at: j.finished_at || j.created_at,
  to: "/jobs",
});

const fromReport = (r) => {
  const status = r.status.toLowerCase();
  return {
    id: `report:${r.report_id}:${status}`,
    kind: "report",
    title: `${humanize(r.report_type)} ${REPORT_OUTCOMES[status]}`,
    detail: status === "completed" ? null : r.error,
    status,
    at: r.completed_at || r.created_at,
    to: "/analytics",
  };
};

const fromGuidance = (d) => ({
  id: `guidance:${d.document_id}:${d.status}`,
  kind: "guidance",
  title: GUIDANCE_OUTCOMES[d.status],
  detail: joined(d.filename, d.error),
  status: d.status,
  at: d.updated_at,
  to: "/report-guidance",
});

/** Every notification: jobs waiting for a person first, then newest first. */
export function buildNotifications({ interventions = [], anomalies = [], jobs = [], reports = [], guidance = [] }) {
  return [
    ...interventions.map(fromIntervention),
    ...anomalies.map(fromAnomaly),
    ...jobs.filter((j) => TERMINAL_STATUSES.has(j.status)).map(fromJob),
    ...reports.filter((r) => REPORT_OUTCOMES[r.status.toLowerCase()]).map(fromReport),
    ...guidance.filter((d) => GUIDANCE_OUTCOMES[d.status]).map(fromGuidance),
  ].sort((a, b) => Number(!!b.actionNeeded) - Number(!!a.actionNeeded) || timeOf(b) - timeOf(a));
}
