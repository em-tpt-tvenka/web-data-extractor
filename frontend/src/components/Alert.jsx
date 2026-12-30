const TONES = {
  error: "bg-red-50 border-red-200 text-red-800",
  success: "bg-emerald-50 border-emerald-200 text-emerald-800",
  info: "bg-violet-50 border-violet/30 text-plum",
};

/** Inline message for errors, successes and notices. `action` is an optional
 * button (e.g. "Try again"). */
export default function Alert({ tone = "info", children, action, className = "" }) {
  return (
    <div
      role={tone === "error" ? "alert" : "status"}
      className={`flex flex-wrap items-center justify-between gap-3 rounded-xl border px-4 py-2.5 text-sm ${TONES[tone]} ${className}`}
    >
      <div className="min-w-0 break-words">{children}</div>
      {action}
    </div>
  );
}
