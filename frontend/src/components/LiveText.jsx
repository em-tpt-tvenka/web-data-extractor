import { useEffect, useState } from "react";

/** Text that depends on the current time (durations, countdowns). Only this
 * small element re-renders each second, not the table or page around it. */
export default function LiveText({ render, live = true }) {
  const [, tick] = useState(0);
  useEffect(() => {
    if (!live) return undefined;
    const t = setInterval(() => tick((n) => n + 1), 1000);
    return () => clearInterval(t);
  }, [live]);
  return <>{render()}</>;
}
