import { useCallback, useEffect, useState } from "react";
import { listPendingChallenges } from "../api/captcha.js";

/** App-level polling hook for active human-intervention requests (login
 * walls, OTP prompts, CAPTCHAs, ...) -- same shape as useTrackedJobs, but
 * mounted once at the app level (App.jsx) rather than page-locally, so the
 * header badge and popup stay live no matter which page is open. */
export function useInterventions(intervalMs = 6000) {
  const [interventions, setInterventions] = useState([]);

  const refresh = useCallback(() => {
    listPendingChallenges()
      .then(setInterventions)
      .catch(() => {});
  }, []);

  useEffect(() => {
    refresh();
    const t = setInterval(refresh, intervalMs);
    return () => clearInterval(t);
  }, [intervalMs, refresh]);

  return { interventions, refresh };
}
