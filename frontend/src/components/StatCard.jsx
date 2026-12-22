const DOT_COLORS = { violet: "bg-violet", coral: "bg-coral", emerald: "bg-emerald-500", plum: "bg-plum" };

export default function StatCard({ value, label, dot = "violet" }) {
  return (
    <div className="bg-ivory rounded-2xl border border-violet/15 p-4">
      <div className="flex items-center justify-between mb-2">
        <span className={`w-2.5 h-2.5 rounded-full ${DOT_COLORS[dot] || DOT_COLORS.violet}`} />
      </div>
      <div className="text-2xl font-bold text-plum">{value}</div>
      <div className="text-xs text-plum/60 mt-0.5">{label}</div>
    </div>
  );
}
