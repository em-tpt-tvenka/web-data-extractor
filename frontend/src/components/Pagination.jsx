/** Page controls for a client-side paginated list: "Showing 11–20 of 57",
 * a rows-per-page picker, and Prev / numbered pages / Next. */

function pageItems(page, pageCount) {
  // Always show first, last, current and its neighbours; "…" for gaps.
  if (pageCount <= 7) return Array.from({ length: pageCount }, (_, i) => i + 1);
  const pages = new Set([1, pageCount, page - 1, page, page + 1]);
  const sorted = [...pages].filter((p) => p >= 1 && p <= pageCount).sort((a, b) => a - b);
  const out = [];
  sorted.forEach((p, i) => {
    if (i > 0 && p - sorted[i - 1] > 1) out.push(`gap-${p}`);
    out.push(p);
  });
  return out;
}

const btn =
  "min-w-[2.25rem] h-9 px-2.5 rounded-lg text-sm font-semibold transition-colors " +
  "focus:outline-none focus-visible:ring-2 focus-visible:ring-violet/50 disabled:opacity-40 disabled:cursor-not-allowed";

export default function Pagination({
  page, pageSize, total, onPageChange, onPageSizeChange, pageSizeOptions = [10, 25, 50, 100],
}) {
  const pageCount = Math.max(1, Math.ceil(total / pageSize));
  const from = total === 0 ? 0 : (page - 1) * pageSize + 1;
  const to = Math.min(total, page * pageSize);

  return (
    <div className="flex flex-wrap items-center justify-between gap-3 pt-4 mt-1 border-t border-violet/15">
      <div className="flex items-center gap-3 text-sm text-plum/70">
        <span>
          Showing <span className="font-semibold text-plum">{from}–{to}</span> of{" "}
          <span className="font-semibold text-plum">{total}</span>
        </span>
        {onPageSizeChange && (
          <label className="flex items-center gap-2">
            <span className="text-muted">Rows</span>
            <select
              value={pageSize}
              onChange={(e) => onPageSizeChange(Number(e.target.value))}
              className="h-9 rounded-lg border border-violet/25 bg-white px-2 text-sm text-plum focus:outline-none focus:ring-2 focus:ring-violet/40"
            >
              {pageSizeOptions.map((n) => <option key={n} value={n}>{n}</option>)}
            </select>
          </label>
        )}
      </div>

      <nav className="flex items-center gap-1" aria-label="Pagination">
        <button
          type="button"
          className={`${btn} text-plum/70 hover:bg-plum/5`}
          onClick={() => onPageChange(page - 1)}
          disabled={page <= 1}
          aria-label="Previous page"
        >
          ‹ Prev
        </button>
        {pageItems(page, pageCount).map((p) =>
          typeof p === "string" ? (
            <span key={p} className="px-1 text-muted select-none">…</span>
          ) : (
            <button
              key={p}
              type="button"
              onClick={() => onPageChange(p)}
              aria-current={p === page ? "page" : undefined}
              className={`${btn} ${p === page ? "bg-violet-600 text-white" : "text-plum hover:bg-lavender/60"}`}
            >
              {p}
            </button>
          )
        )}
        <button
          type="button"
          className={`${btn} text-plum/70 hover:bg-plum/5`}
          onClick={() => onPageChange(page + 1)}
          disabled={page >= pageCount}
          aria-label="Next page"
        >
          Next ›
        </button>
      </nav>
    </div>
  );
}
