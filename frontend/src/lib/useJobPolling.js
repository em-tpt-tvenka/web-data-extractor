import { useCallback, useEffect, useRef, useState } from "react";
import { getJob, TERMINAL_STATUSES } from "../api/jobs";
import { listTrackedJobs, removeTrackedJob, updateTrackedJob } from "./jobTracker";

/** Polls every tracked job's real status (GET /jobs/{id}) every few seconds
 * until it reaches a terminal status, then stops polling that job. A
 * terminal job is instead checked for existence once per page load -- if its
 * backend record is gone (e.g. local_data/jobs/ or the records db was wiped),
 * it's dropped from tracking automatically, no manual "clear history" needed. */
export function useTrackedJobs(intervalMs = 4000) {
  const [jobs, setJobs] = useState(() => listTrackedJobs());
  const timer = useRef(null);
  const checkedTerminal = useRef(new Set());

  const refresh = useCallback(async () => {
    const tracked = listTrackedJobs();
    const live = tracked.filter((j) => !TERMINAL_STATUSES.has(j.status));
    const toCheck = tracked.filter(
      (j) => TERMINAL_STATUSES.has(j.status) && !checkedTerminal.current.has(j.job_id)
    );

    await Promise.all(
      live.map(async (j) => {
        try {
          const fresh = await getJob(j.job_id);
          updateTrackedJob(j.job_id, fresh);
        } catch (err) {
          if (err.status === 404) removeTrackedJob(j.job_id);
          // otherwise (e.g. server restarted): leave last-known state
        }
      })
    );

    await Promise.all(
      toCheck.map(async (j) => {
        checkedTerminal.current.add(j.job_id);
        try {
          await getJob(j.job_id);
        } catch (err) {
          if (err.status === 404) removeTrackedJob(j.job_id);
        }
      })
    );

    setJobs(listTrackedJobs());
  }, []);

  useEffect(() => {
    refresh();
    timer.current = setInterval(refresh, intervalMs);
    return () => clearInterval(timer.current);
  }, [intervalMs, refresh]);

  return { jobs };
}
