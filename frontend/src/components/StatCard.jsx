const TONES = {
  violet: "bg-violet-50 text-violet-600",
  coral: "bg-coral/15 text-coral-600",
  emerald: "bg-emerald-50 text-emerald-700",
  sky: "bg-sky-50 text-sky-700",
};

/** Headline number for a dashboard row. */
export default function StatCard({ value, label, hint, icon: Icon, tone = "violet" }) {
  return (
    <div className="bg-white rounded-2xl border border-violet/20 shadow-card p-4 flex items-start gap-3">
      {Icon && (
        <span className={`flex items-center justify-center w-10 h-10 rounded-xl shrink-0 ${TONES[tone]}`}>
          <Icon aria-hidden="true" />
        </span>
      )}
      <div className="min-w-0">
        <div className="text-2xl font-bold text-plum leading-tight">{value}</div>
        <div className="text-sm text-plum mt-0.5">{label}</div>
        {hint && <div className="text-xs text-muted">{hint}</div>}
      </div>
    </div>
  );
}

/** Compact number tile, used inside drawers and modals. */
export function StatTile({ label, value, tone = "text-plum" }) {
  return (
    <div className="rounded-xl bg-lilac border border-violet/15 px-3 py-2.5">
      <div className="text-xs text-muted">{label}</div>
      <div className={`text-lg font-semibold mt-0.5 ${tone}`}>{value}</div>
    </div>
  );
}
