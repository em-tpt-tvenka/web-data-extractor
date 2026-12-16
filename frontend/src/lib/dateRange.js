// The backend's date_range.type only has 5 values (monthly/quarterly =
// rolling windows relative to today, last_1_year/last_2_years, and custom --
// see app/schemas/scraping.py's DateRangeType + app/core/periods.py's
// resolve_window). Specific calendar quarters ("Q1 2026") aren't a distinct
// backend type; they're built here as a "custom" start_date/end_date pair,
// which the backend already fully supports.

function toISODate(d) {
  return d.toISOString().slice(0, 10);
}

function quarterBounds(year, quarter) {
  const startMonth = (quarter - 1) * 3; // 0-indexed
  const start = new Date(Date.UTC(year, startMonth, 1));
  const end = new Date(Date.UTC(year, startMonth + 3, 0)); // last day of the quarter
  return { start: toISODate(start), end: toISODate(end) };
}

const QUARTER_LABEL = ["Jan–Mar", "Apr–Jun", "Jul–Sep", "Oct–Dec"];

/** Recent calendar quarters (this one first, going back 2 years). */
export function recentQuarterOptions(count = 8) {
  const now = new Date();
  let year = now.getUTCFullYear();
  let quarter = Math.floor(now.getUTCMonth() / 3) + 1;
  const options = [];
  for (let i = 0; i < count; i++) {
    options.push({
      value: `quarter:${year}:${quarter}`,
      label: `Q${quarter} ${year} (${QUARTER_LABEL[quarter - 1]})`,
    });
    quarter -= 1;
    if (quarter === 0) {
      quarter = 4;
      year -= 1;
    }
  }
  return options;
}

export const DATE_RANGE_GROUPS = [
  {
    label: "Rolling window",
    options: [
      { value: "last_1_year", label: "Last 1 year" },
      { value: "last_2_years", label: "Last 2 years" },
      { value: "monthly", label: "This month (rolling 30 days)" },
      { value: "quarterly", label: "Last 3 months (rolling)" },
    ],
  },
  {
    label: "Calendar quarter",
    options: recentQuarterOptions(),
  },
  {
    label: "Custom",
    options: [{ value: "custom", label: "Custom range…" }],
  },
];

/** Turns a selection (one of the values above) into the actual
 * scraping_options.date_range payload the API expects. */
export function resolveDateRange(selection, customStart, customEnd) {
  if (selection === "custom") {
    return { type: "custom", start_date: customStart || null, end_date: customEnd || null };
  }
  const quarterMatch = /^quarter:(\d+):(\d)$/.exec(selection);
  if (quarterMatch) {
    const { start, end } = quarterBounds(Number(quarterMatch[1]), Number(quarterMatch[2]));
    return { type: "custom", start_date: start, end_date: end };
  }
  return { type: selection };
}
