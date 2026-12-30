/** Pick one of a few options (tabs, categories).
 * `options`: [{ value, label }]. */
export default function SegmentedControl({ options, value, onChange, label, className = "" }) {
  return (
    <div role="group" aria-label={label} className={`inline-flex flex-wrap gap-1 p-1 rounded-xl bg-lilac border border-violet/15 ${className}`}>
      {options.map((o) => (
        <button
          key={o.value}
          type="button"
          aria-pressed={o.value === value}
          onClick={() => onChange(o.value)}
          className={`px-3.5 h-8 rounded-lg text-sm font-semibold transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-violet-500 ${
            o.value === value ? "bg-white text-violet-700 shadow-sm" : "text-muted hover:text-plum"
          }`}
        >
          {o.label}
        </button>
      ))}
    </div>
  );
}
