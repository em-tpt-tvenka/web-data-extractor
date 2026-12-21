// Every timestamp this app stores/returns is UTC (backend uses utcnow()
// throughout). Left to the browser's own locale, `toLocaleString()` renders
// in whatever timezone the machine running the browser happens to be set
// to, which is misleading for a team operating out of India -- so every
// timestamp in the UI is explicitly rendered in IST (Asia/Kolkata) instead
// of relying on the viewer's local OS/browser timezone.
const IST_TIME_ZONE = "Asia/Kolkata";

// The backend serializes its UTC datetimes without a trailing "Z"/offset
// (e.g. "2026-12-18T11:22:26.731000") -- a plain, timezone-less ISO string.
// Per the ECMAScript Date Time String spec, `new Date()` parses a string
// like that as *local* time, not UTC, so on a machine whose OS timezone is
// already IST, the instant it produces is silently wrong by exactly the
// IST offset (5:30) -- converting it to IST afterwards then shows the
// original UTC wall-clock numbers unchanged instead of the real IST time.
// Every timestamp this app stores/returns is UTC (backend uses utcnow()
// throughout), so a string with no zone designator is always UTC here;
// appending "Z" (once) before parsing fixes the interpretation regardless
// of the viewing machine's own OS timezone.
function toUTCDate(iso) {
  const withZone = /[Zz]$|[+-]\d{2}:?\d{2}$/.test(iso) ? iso : `${iso}Z`;
  return new Date(withZone);
}

/** e.g. "18/12/2026, 10:42:49 am IST" */
export function formatIST(iso) {
  if (!iso) return "—";
  const d = toUTCDate(iso);
  if (Number.isNaN(d.getTime())) return "—";
  return `${d.toLocaleString("en-IN", { timeZone: IST_TIME_ZONE })} IST`;
}

/** e.g. "Thu" -- for short weekday/day labels (charts, small table cells). */
export function formatISTWeekday(iso) {
  if (!iso) return "—";
  const d = toUTCDate(iso);
  if (Number.isNaN(d.getTime())) return "—";
  return d.toLocaleDateString("en-IN", { timeZone: IST_TIME_ZONE, weekday: "short" });
}
