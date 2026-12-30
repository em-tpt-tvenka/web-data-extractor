import { useState } from "react";

const PLOT_HEIGHT = 170;

/** Single-series column chart in plain HTML (no chart library to download).
 * The highest column is labelled; hovering or focusing any column shows its
 * value. Screen readers get the same data as a table.
 * `data`: [{ key, label, value }]; `unit`: e.g. "records". */
export default function BarChart({ data, unit, caption }) {
  const [active, setActive] = useState(null);
  const max = Math.max(...data.map((d) => d.value), 0);
  const peak = max > 0 ? data.findIndex((d) => d.value === max) : -1;

  return (
    <figure>
      <div className="flex items-end border-b border-violet/40" style={{ height: PLOT_HEIGHT + 28 }}>
        {data.map((d, i) => {
          const on = active === i;
          return (
            <div
              key={d.key}
              tabIndex={0}
              role="img"
              aria-label={`${d.label}: ${d.value.toLocaleString()} ${unit}`}
              onMouseEnter={() => setActive(i)}
              onMouseLeave={() => setActive(null)}
              onFocus={() => setActive(i)}
              onBlur={() => setActive(null)}
              className="flex-1 h-full flex flex-col justify-end items-center rounded-t-lg hover:bg-lilac focus:outline-none focus-visible:bg-lilac"
            >
              {on ? (
                <span className="mb-1.5 px-2 py-0.5 rounded-md bg-plum text-white text-xs font-semibold whitespace-nowrap">
                  {d.value.toLocaleString()} {unit}
                </span>
              ) : i === peak ? (
                <span className="mb-1.5 text-xs font-semibold text-plum">{d.value.toLocaleString()}</span>
              ) : null}
              <span
                className={`w-6 rounded-t ${on ? "bg-violet-600" : "bg-violet-500"}`}
                // At least 2px, so a small day is not mistaken for an empty one.
                style={{ height: d.value ? Math.max(2, (d.value / max) * PLOT_HEIGHT) : 0 }}
              />
            </div>
          );
        })}
      </div>
      <div className="flex mt-2" aria-hidden="true">
        {data.map((d) => <span key={d.key} className="flex-1 text-center text-xs text-muted">{d.label}</span>)}
      </div>
      <table className="sr-only">
        <caption>{caption}</caption>
        <tbody>
          {data.map((d) => <tr key={d.key}><th scope="row">{d.label}</th><td>{d.value} {unit}</td></tr>)}
        </tbody>
      </table>
    </figure>
  );
}
