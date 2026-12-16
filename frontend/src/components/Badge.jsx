const STATUS_STYLES = {
  pending: "bg-plum/10 text-plum/70",
  queued: "bg-plum/10 text-plum/70",
  running: "bg-sky-100 text-sky-700",
  waiting_for_verification: "bg-coral/20 text-coral",
  completed: "bg-emerald-100 text-emerald-700",
  completed_with_warnings: "bg-amber-100 text-amber-700",
  access_restricted: "bg-red-100 text-red-700",
  network_error: "bg-red-100 text-red-700",
  failed: "bg-red-100 text-red-700",
  cancelled: "bg-plum/10 text-plum/60",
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
};

export default function Badge({ status, children }) {
  if (children) {
    return (
      <span className="text-xs font-semibold px-2.5 py-1 rounded-full bg-violet/15 text-plum">
        {children}
      </span>
    );
  }
  const style = STATUS_STYLES[status] || "bg-plum/10 text-plum/70";
  return (
    <span className={`text-xs font-semibold px-2.5 py-1 rounded-full whitespace-nowrap ${style}`}>
      {STATUS_LABELS[status] || status}
    </span>
  );
}
