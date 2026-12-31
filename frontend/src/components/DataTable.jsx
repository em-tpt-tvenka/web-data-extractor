import { useEffect, useState } from "react";
import EmptyState from "./EmptyState.jsx";
import Pagination from "./Pagination.jsx";
import { CutTextCell } from "./Tooltip.jsx";

const SKELETON_ROWS = 5;

/** The app's table.
 *
 * `columns`: [{ key, label, render?(row), align?: "right", className? }]. Text
 * longer than its cell is cut off; hovering it shows the full text.
 * `loading`: placeholder rows before the first data arrives.
 * `stale`: the rows are being replaced; they stay visible, dimmed.
 * In a `<Card fill>` only the rows scroll; the column names stay on top.
 * `paginate`: rows per page, for a list that is already fully loaded. */
export default function DataTable({
  columns, rows, keyField = "id", emptyMessage = "No data yet.", loading = false, stale = false, paginate,
}) {
  const [page, setPage] = useState(1);
  const total = rows?.length || 0;
  const pageCount = paginate ? Math.max(1, Math.ceil(total / paginate)) : 1;
  useEffect(() => {
    if (page > pageCount) setPage(pageCount);
  }, [page, pageCount]);

  if (!loading && total === 0) return <EmptyState message={emptyMessage} />;

  const shown = paginate && rows ? rows.slice((page - 1) * paginate, page * paginate) : rows;
  const alignOf = (col) => (col.align === "right" ? "text-right tabular-nums" : "text-left");

  return (
    <>
      <div key={page} className={`relative flex-1 min-h-0 overflow-auto -mx-5 transition-opacity ${stale ? "opacity-50" : ""}`} aria-busy={loading || stale}>
        <table className="w-full text-sm text-plum">
          <thead className="sticky top-0 z-10">
            <tr className="text-muted text-xs bg-lilac shadow-[inset_0_1px_0_#EEE6F3,inset_0_-1px_0_#EEE6F3]">
              {columns.map((col) => (
                <th key={col.key} className={`px-3 first:pl-5 last:pr-5 py-2.5 font-semibold whitespace-nowrap ${alignOf(col)}`}>
                  {col.label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {loading
              ? Array.from({ length: SKELETON_ROWS }, (_, i) => (
                <tr key={i} className="border-b border-violet/10 last:border-0">
                  {columns.map((col) => (
                    <td key={col.key} className="px-3 first:pl-5 last:pr-5 py-3.5">
                      <span className="block h-3 w-3/4 min-w-[2.5rem] rounded bg-lavender/70 animate-pulse" />
                    </td>
                  ))}
                </tr>
              ))
              : shown.map((row) => (
                <tr key={row[keyField]} className="border-b border-violet/10 last:border-0 hover:bg-violet-50/60 transition-colors">
                  {columns.map((col) => {
                    const value = row[col.key];
                    const cell = col.render ? col.render(row) : value ?? "—";
                    // Action cells hold buttons: cutting them off would hide some.
                    const Cell = col.key === "actions" ? "td" : CutTextCell;
                    const fit = col.key === "actions" ? "" : `truncate ${col.className || "max-w-[220px]"}`;
                    return (
                      <Cell key={col.key} className={`px-3 first:pl-5 last:pr-5 py-2.5 align-middle ${alignOf(col)} ${fit}`}>
                        {cell}
                      </Cell>
                    );
                  })}
                </tr>
              ))}
          </tbody>
        </table>
      </div>
      {paginate && total > paginate && (
        <Pagination page={page} pageSize={paginate} total={total} onPageChange={setPage} />
      )}
    </>
  );
}
