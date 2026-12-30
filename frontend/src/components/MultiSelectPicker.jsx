import { useMemo, useState } from "react";
import { SearchInput } from "./inputs.jsx";

// "Categories" -> "category", for the search box text.
const NAMES = { Products: "product", Brands: "brand", Platforms: "platform", Sellers: "seller", Categories: "category" };

/** A generic multi-select: a search box over `options` and a checkbox list,
 * click to toggle. `options` is [{ value, label }, ...]; `value` is the
 * selected array of `value`s.
 * By default, selected options are also shown as removable pills above the
 * search box and the list keeps its original order.
 * `selectedFirst` (optional): no pills; selected options are listed first
 * instead, in the order they were picked.
 * `previewLimit` (optional): show only the first N options (never fewer than
 * the selected ones when `selectedFirst`); each "View more" click adds N more;
 * a search shows every match. */
export default function MultiSelectPicker({
  label, description, options, value, onChange, placeholder, previewLimit, selectedFirst = false,
}) {
  const [query, setQuery] = useState("");
  // How many extra pages of `previewLimit` options "View more" has revealed.
  const [pages, setPages] = useState(0);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    const matches = q ? options.filter((o) => o.label.toLowerCase().includes(q)) : options;
    if (!selectedFirst) return matches;
    const rank = new Map(value.map((v, i) => [v, i]));
    const selected = matches.filter((o) => rank.has(o.value)).sort((a, b) => rank.get(a.value) - rank.get(b.value));
    const rest = matches.filter((o) => !rank.has(o.value));
    return [...selected, ...rest];
  }, [options, query, value, selectedFirst]);

  const searching = query.trim() !== "";
  // Never hide a selected option behind "View more", even past the limit.
  // Each "View more" click adds another `previewLimit` options.
  const step = previewLimit || 0;
  const baseLimit = selectedFirst ? Math.max(step, value.length) : step;
  const limited = Boolean(previewLimit) && !searching && filtered.length > baseLimit;
  const shownLimit = baseLimit + pages * step;
  const visible = limited ? filtered.slice(0, shownLimit) : filtered;
  const hasMore = limited && shownLimit < filtered.length;
  const expanded = limited && pages > 0;

  function toggle(v) {
    onChange(value.includes(v) ? value.filter((x) => x !== v) : [...value, v]);
  }

  function labelOf(v) {
    return options.find((o) => o.value === v)?.label || v;
  }

  return (
    <div className="mb-3">
      <p className="flex items-baseline justify-between text-sm font-medium text-plum mb-1.5">
        {label}
        <span className="text-xs font-normal text-muted">{value.length ? `${value.length} selected` : "All"}</span>
      </p>
      {description && <p className="text-xs text-muted mb-2">{description}</p>}

      {!selectedFirst && value.length > 0 && (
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
                className="text-muted hover:text-plum leading-none"
                aria-label={`Remove ${labelOf(v)}`}
              >
                ×
              </button>
            </span>
          ))}
        </div>
      )}

      <SearchInput
        value={query}
        onChange={setQuery}
        label={`Search ${label.toLowerCase()}`}
        placeholder={placeholder || `Search by ${NAMES[label] || label.toLowerCase()} name`}
        className="mb-1.5"
      />
      <div
        className={`${
          expanded ? "max-h-96" : "max-h-40"
        } overflow-y-auto rounded-lg border border-violet/15 bg-white divide-y divide-violet/10`}
      >
        {filtered.length === 0 && (
          <p className="text-xs text-muted px-3 py-2">No options found.</p>
        )}
        {visible.map((o) => (
          <button
            type="button"
            key={o.value}
            aria-pressed={value.includes(o.value)}
            onClick={() => toggle(o.value)}
            className={`w-full text-left px-3 py-1.5 text-sm flex items-center gap-2 hover:bg-lavender/30 ${
              value.includes(o.value) ? "bg-violet/10 text-plum font-medium" : "text-plum/80"
            }`}
          >
            <input type="checkbox" readOnly tabIndex={-1} aria-hidden="true" checked={value.includes(o.value)} className="accent-violet-600" />
            {o.label}
          </button>
        ))}
        {limited && (hasMore || expanded) && (
          <div className="flex">
            {hasMore && (
              <button
                type="button"
                onClick={() => setPages((p) => p + 1)}
                className="flex-1 px-3 py-2 text-sm font-semibold text-violet-600 hover:bg-lavender/30 text-center"
              >
                View more
              </button>
            )}
            {expanded && (
              <button
                type="button"
                onClick={() => setPages(0)}
                className="flex-1 px-3 py-2 text-sm font-semibold text-muted hover:bg-lavender/30 text-center"
              >
                Show less
              </button>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
