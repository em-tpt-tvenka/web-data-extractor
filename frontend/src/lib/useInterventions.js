import { useCallback } from "react";
import { listPendingChallenges } from "../api/captcha.js";
import { usePolledState, usePolling } from "./usePolling.js";

/** App-level polling hook for active human-intervention requests (login
 * walls, OTP prompts, CAPTCHAs, ...) -- mounted once at the app level
 * (App.jsx), so the header badge and popup stay live no matter which page is
 * open. The CAPTCHA & Access page gets the same list as a prop instead of
 * polling it a second time. */
export function useInterventions(intervalMs = 6000) {
  const [interventions, setInterventions] = usePolledState([]);

  const refresh = useCallback(async () => {
    try {
      setInterventions(await listPendingChallenges());
    } catch {
      // keep the last known list
    }
  }, [setInterventions]);

  usePolling(refresh, intervalMs);

  return { interventions, refresh };
}
