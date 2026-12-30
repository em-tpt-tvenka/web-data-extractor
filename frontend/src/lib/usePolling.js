import { useCallback, useEffect, useRef, useState } from "react";

/** Calls `callback` every `intervalMs` while `enabled`.
 *
 * - Pauses while the browser tab is hidden and runs at once when it is shown.
 * - The next call is scheduled only after the previous one finished, so a
 *   slow server never gets overlapping requests.
 * - `immediate: false` waits one interval before the first call. */
export function usePolling(callback, intervalMs, { enabled = true, immediate = true } = {}) {
  const latest = useRef(callback);
  latest.current = callback;

  useEffect(() => {
    if (!enabled) return undefined;
    let stopped = false;
    let running = false;
    let timer = null;

    async function run() {
      clearTimeout(timer);
      if (stopped || running || document.hidden) return;
      running = true;
      try {
        await latest.current();
      } catch {
        // keep the last known state; the next call tries again
      }
      running = false;
      if (!stopped) timer = setTimeout(run, intervalMs);
    }

    if (immediate) run();
    else timer = setTimeout(run, intervalMs);
    document.addEventListener("visibilitychange", run);
    return () => {
      stopped = true;
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", run);
    };
  }, [intervalMs, enabled, immediate]);
}

/** useState for polled data: storing data equal to what is already there is a
 * no-op, so an unchanged poll result does not re-render the page. */
export function usePolledState(initial) {
  const [value, setValue] = useState(initial);
  const set = useCallback((next) => {
    setValue((prev) => (JSON.stringify(prev) === JSON.stringify(next) ? prev : next));
  }, []);
  return [value, set];
}
