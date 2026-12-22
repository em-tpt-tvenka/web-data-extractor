export default function LoadingSpinner({ label = "Loading…" }) {
  return (
    <div className="flex items-center gap-3 text-sm text-plum/60 py-5 justify-center">
      <span className="w-4 h-4 rounded-full border-2 border-violet/30 border-t-violet animate-spin" />
      {label}
    </div>
  );
}
