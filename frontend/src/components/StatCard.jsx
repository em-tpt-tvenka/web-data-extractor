import DemoBadge from "./DemoBadge.jsx";

const DOT_COLORS = { violet: "bg-violet", coral: "bg-coral", emerald: "bg-emerald-500", plum: "bg-plum" };

export default function StatCard({ value, label, dot = "violet", demo = false }) {
  return (
    <div className="bg-ivory rounded-2xl border border-violet/15 p-5">
      <div className="flex items-center justify-between mb-3">
        <span className={`w-2.5 h-2.5 rounded-full ${DOT_COLORS[dot] || DOT_COLORS.violet}`} />
        {demo && <DemoBadge />}
      </div>
      <div className="text-3xl font-bold text-plum">{value}</div>
      <div className="text-sm text-plum/60 mt-1">{label}</div>
    </div>
  );
}
