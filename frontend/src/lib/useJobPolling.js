import { useEffect, useRef, useState } from "react";
import { getJob, TERMINAL_STATUSES } from "../api/jobs";
import { listTrackedJobs, updateTrackedJob } from "./jobTracker";

/** Polls every tracked job's real status (GET /jobs/{id}) every few seconds
 * until it reaches a terminal status, then stops polling that job. */
export function useTrackedJobs(intervalMs = 4000) {
  const [jobs, setJobs] = useState(() => listTrackedJobs());
  const timer = useRef(null);

  useEffect(() => {
    async function refresh() {
      const tracked = listTrackedJobs();
      const live = tracked.filter((j) => !TERMINAL_STATUSES.has(j.status));
      if (live.length) {
        await Promise.all(
          live.map(async (j) => {
            try {
              const fresh = await getJob(j.job_id);
              updateTrackedJob(j.job_id, fresh);
            } catch {
              // job lookup failed (e.g. server restarted); leave last-known state
            }
          })
        );
      }
      setJobs(listTrackedJobs());
    }
    refresh();
    timer.current = setInterval(refresh, intervalMs);
    return () => clearInterval(timer.current);
  }, [intervalMs]);

  return jobs;
}
