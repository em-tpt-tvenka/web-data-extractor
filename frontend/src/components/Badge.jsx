import { humanize } from "../lib/labels.js";
import Tooltip from "./Tooltip.jsx";

const STATUS_STYLES = {
  pending: "bg-plum/10 text-plum/70",
  queued: "bg-plum/10 text-plum/70",
  running: "bg-sky-100 text-sky-700",
  waiting_for_verification: "bg-coral/15 text-coral-600",
  completed: "bg-emerald-100 text-emerald-700",
  completed_with_warnings: "bg-amber-100 text-amber-800",
  access_restricted: "bg-red-100 text-red-700",
  network_error: "bg-red-100 text-red-700",
  failed: "bg-red-100 text-red-700",
  cancelled: "bg-plum/10 text-muted",
  data_processing: "bg-sky-100 text-sky-700",
  analytics_running: "bg-sky-100 text-sky-700",
  summary_saved: "bg-sky-100 text-sky-700",
  llm_generating: "bg-sky-100 text-sky-700",
  validating: "bg-sky-100 text-sky-700",
  generating_files: "bg-sky-100 text-sky-700",
  partially_completed: "bg-amber-100 text-amber-800",
  // Report Guidance Knowledge Base: document ingestion + spec review states.
  parsing: "bg-sky-100 text-sky-700",
  ready: "bg-emerald-100 text-emerald-700",
  draft: "bg-amber-100 text-amber-800",
  approved: "bg-emerald-100 text-emerald-700",
  deprecated: "bg-plum/10 text-muted",
  // CAPTCHA & Access: intervention outcomes, anomaly states and severities.
  waiting_for_human: "bg-coral/15 text-coral-600",
  resolved: "bg-emerald-100 text-emerald-700",
  verification_completed: "bg-emerald-100 text-emerald-700",
  timed_out: "bg-amber-100 text-amber-800",
  open: "bg-amber-100 text-amber-800",
  acknowledged: "bg-plum/10 text-muted",
  info: "bg-sky-100 text-sky-700",
  warning: "bg-amber-100 text-amber-800",
  high: "bg-red-100 text-red-700",
  critical: "bg-red-100 text-red-700",
};

const STATUS_LABELS = {
  pending: "Pending",
  queued: "Queued",
  running: "Running",
  waiting_for_verification: "Needs Verification",
  completed: "Completed",
  completed_with_warnings: "Completed (warnings)",
  access_restricted: "Access Restricted",
  network_error: "Network Error",
  failed: "Failed",
  cancelled: "Cancelled",
  data_processing: "Processing Data",
  analytics_running: "Running Analytics",
  summary_saved: "Summary Saved",
  llm_generating: "Generating Insights",
  validating: "Validating",
  generating_files: "Generating Files",
  partially_completed: "Partially Completed",
  parsing: "Parsing",
  ready: "Ready",
  draft: "Draft",
  approved: "Approved",
  deprecated: "Deprecated",
  waiting_for_human: "Waiting for you",
};

export default function Badge({ status, children, title }) {
  if (children) {
    return (
      <span className="text-xs font-semibold px-2.5 py-1 rounded-full bg-violet/15 text-plum">
        {children}
      </span>
    );
  }
  const key = typeof status === "string" ? status.toLowerCase() : status;
  const style = STATUS_STYLES[key] || "bg-plum/10 text-plum/70";
  const pill = (
    <span
      className={`text-xs font-semibold px-2.5 py-1 rounded-full whitespace-nowrap ${style} ${title ? "cursor-help" : ""}`}
    >
      {STATUS_LABELS[key] || humanize(status)}
    </span>
  );
  return title ? <Tooltip content={title}>{pill}</Tooltip> : pill;
}
