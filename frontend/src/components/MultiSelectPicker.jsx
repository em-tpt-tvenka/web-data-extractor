import { useMemo, useState } from "react";

/** A generic multi-select: a search box over `options`, click to toggle, and
 * selected items shown as removable pills below. `options` is
 * [{ value, label }, ...]; `value` is the selected array of `value`s. */
export default function MultiSelectPicker({ label, description, options, value, onChange, placeholder }) {
  const [query, setQuery] = useState("");

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return options;
    return options.filter((o) => o.label.toLowerCase().includes(q));
  }, [options, query]);

  function toggle(v) {
    onChange(value.includes(v) ? value.filter((x) => x !== v) : [...value, v]);
  }

  function labelOf(v) {
    return options.find((o) => o.value === v)?.label || v;
  }

  return (
    <div className="mb-3">
      <label className="block text-sm font-medium text-plum mb-1">{label}</label>
      {description && <p className="text-xs text-plum/50 mb-2">{description}</p>}

      {value.length > 0 && (
        <div className="flex flex-wrap gap-1.5 mb-2">
          {value.map((v) => (
            <span
              key={v}
              className="inline-flex items-center gap-1 text-xs font-semibold px-2.5 py-1 rounded-full bg-violet/15 text-plum"
            >
              {labelOf(v)}
              <button
                type="button"
                onClick={() => toggle(v)}
                className="text-plum/50 hover:text-plum leading-none"
                aria-label={`Remove ${labelOf(v)}`}
              >
                ×
              </button>
            </span>
          ))}
        </div>
      )}

      <input
        type="text"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        placeholder={placeholder || `Search ${label.toLowerCase()}…`}
        className="w-full rounded-lg border border-violet/25 bg-white px-3 py-1.5 text-sm text-plum mb-1.5 focus:outline-none focus:ring-2 focus:ring-violet/40"
      />
      <div className="max-h-40 overflow-y-auto rounded-lg border border-violet/15 bg-white divide-y divide-violet/10">
        {filtered.length === 0 && (
          <p className="text-xs text-plum/40 px-3 py-2">No options found.</p>
        )}
        {filtered.map((o) => (
          <button
            type="button"
            key={o.value}
            onClick={() => toggle(o.value)}
            className={`w-full text-left px-3 py-1.5 text-sm flex items-center gap-2 hover:bg-lavender/30 ${
              value.includes(o.value) ? "bg-violet/10 text-plum font-medium" : "text-plum/80"
            }`}
          >
            <input type="checkbox" readOnly checked={value.includes(o.value)} className="accent-violet" />
            {o.label}
          </button>
        ))}
      </div>
    </div>
  );
}
