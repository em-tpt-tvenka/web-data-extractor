import { useCallback, useState } from "react";
import { listJobs } from "../api/jobs";
import { usePolledState, usePolling } from "./usePolling.js";

/** Polls the server's own job history (GET /jobs) every few seconds --
 * backed by MongoDB/local_data/jobs (whichever settings.use_mongodb picks),
 * not a client-only list. Shows every job regardless of which browser
 * started it. `loading` is true until the first response (or failure);
 * `error` is set while the latest request failed. */
export function useTrackedJobs(intervalMs = 4000, limit = 100) {
  const [jobs, setJobs] = usePolledState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  const refresh = useCallback(async () => {
    try {
      setJobs(await listJobs(limit));
      setError(null);
    } catch (err) {
      setError(err.message); // keep the last known jobs (e.g. a brief server restart)
    } finally {
      setLoading(false);
    }
  }, [limit, setJobs]);

  usePolling(refresh, intervalMs);

  return { jobs, loading, error, refresh };
}
