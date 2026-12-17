import { useCallback, useEffect, useRef, useState } from "react";
import { listJobs } from "../api/jobs";

/** Polls the server's own job history (GET /jobs) every few seconds --
 * backed by MongoDB/local_data/jobs (whichever settings.use_mongodb picks),
 * not a client-only list. Shows every job regardless of which browser
 * started it. */
export function useTrackedJobs(intervalMs = 4000, limit = 100) {
  const [jobs, setJobs] = useState([]);
  const timer = useRef(null);

  const refresh = useCallback(async () => {
    try {
      setJobs(await listJobs(limit));
    } catch {
      // leave last-known state (e.g. a brief server restart)
    }
  }, [limit]);

  useEffect(() => {
    refresh();
    timer.current = setInterval(refresh, intervalMs);
    return () => clearInterval(timer.current);
  }, [intervalMs, refresh]);

  return { jobs, refresh };
}
