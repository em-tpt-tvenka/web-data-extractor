import EmptyState from "./EmptyState.jsx";
import Tooltip from "./Tooltip.jsx";

export default function DataTable({ columns, rows, keyField = "id", emptyMessage = "No data yet." }) {
  if (!rows || rows.length === 0) {
    return <EmptyState message={emptyMessage} />;
  }
  return (
    <div className="overflow-x-auto -mx-6">
      <table className="w-full text-sm">
        <thead>
          <tr className="text-left text-plum/50 text-xs uppercase tracking-wide border-b border-violet/15">
            {columns.map((col) => (
              <th key={col.key} className="px-6 py-2.5 font-semibold whitespace-nowrap">
                {col.label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr
              key={row[keyField]}
              className="border-b border-violet/10 last:border-0 hover:bg-lilac/40"
            >
              {columns.map((col) => {
                const value = row[col.key];
                const cell = col.render ? col.render(row) : value ?? "—";
                const content = !col.render && typeof value === "string" && value.length > 24 ? cell : null;
                // Action cells hold buttons, not text -- the usual
                // max-width/truncate (sized for long text values) would
                // squeeze a row of buttons into a sliver and force them
                // onto wrapped stacked lines instead of a tidy row.
                const cellClassName = col.key === "actions"
                  ? "px-6 py-3 align-middle"
                  : "px-6 py-3 align-middle max-w-[220px] truncate";
                return (
                  <td key={col.key} className={cellClassName}>
                    {content ? <Tooltip content={content}>{cell}</Tooltip> : cell}
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
