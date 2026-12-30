import { formatIST } from "../lib/formatTime.js";

/** A timestamp on two short lines: date, then time (IST). */
export default function DateTime({ value }) {
  // "28/12/2026, 11:59:58 am IST"
  const [date, time] = formatIST(value).split(", ");
  return (
    <div className="whitespace-nowrap">
      <div className="text-plum">{date}</div>
      {time && <div className="text-xs text-muted">{time}</div>}
    </div>
  );
}
