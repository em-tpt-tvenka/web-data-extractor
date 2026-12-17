import { useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import Button from "./Button.jsx";
import { resolveChallenge, startInstagramLogin, startAmazonLogin } from "../api/captcha.js";
import { cancelJob } from "../api/jobs.js";
import { dismiss, isDismissed } from "../lib/interventionDismissal.js";
import { interventionTypeLabel, remainingTime } from "../lib/interventionLabels.js";

/** A one-at-a-time toast for a newly-seen active intervention (login wall,
 * OTP prompt, CAPTCHA, ...). Shown once per challenge_id -- dismissing it
 * only hides the toast locally; the request stays fully live and actionable
 * from the CAPTCHA & Access page (the persistent Action Center). */
export default function InterventionPopup({ interventions, onRefresh }) {
  const navigate = useNavigate();
  const [busy, setBusy] = useState(false);
  const [, setTick] = useState(0);

  const current = useMemo(
    () => interventions.find((c) => !isDismissed(c.challenge_id)),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [interventions]
  );

  useEffect(() => {
    if (!current) return;
    const t = setInterval(() => setTick((n) => n + 1), 1000);
    return () => clearInterval(t);
  }, [current]);

  if (!current) return null;

  function handleDismiss() {
    dismiss(current.challenge_id);
    setTick((n) => n + 1);
  }

  async function handleResolve() {
    setBusy(true);
    try {
      await resolveChallenge(current.challenge_id, "Resolved from popup");
      dismiss(current.challenge_id);
      onRefresh?.();
    } finally {
      setBusy(false);
    }
  }

  async function handleCancelJob() {
    setBusy(true);
    try {
      await cancelJob(current.job_id);
      dismiss(current.challenge_id);
      onRefresh?.();
    } finally {
      setBusy(false);
    }
  }

  function handleOpenActionCenter() {
    dismiss(current.challenge_id);
    navigate("/captcha");
  }

  async function handleInstagramLogin() {
    setBusy(true);
    try {
      await startInstagramLogin();
    } catch {
      // Best-effort -- the Chrome window still opens from CAPTCHA & Access
      // (which also surfaces its own status) even if this toast can't.
    } finally {
      setBusy(false);
      dismiss(current.challenge_id);
      onRefresh?.();
    }
  }

  async function handleAmazonLogin() {
    setBusy(true);
    try {
      await startAmazonLogin(current.access?.marketplace);
    } catch {
      // Best-effort -- the Chrome window still opens from CAPTCHA & Access
      // (which also surfaces its own status) even if this toast can't.
    } finally {
      setBusy(false);
      dismiss(current.challenge_id);
      onRefresh?.();
    }
  }

  const remaining = remainingTime(current.wait_deadline_at);

  return (
    <div className="fixed bottom-6 right-6 z-[900] w-[360px] rounded-2xl bg-ivory border border-violet/20 shadow-2xl shadow-plum/20 p-5">
      <div className="flex items-start justify-between gap-3 mb-2">
        <div>
          <p className="text-[11px] font-bold uppercase tracking-wider text-coral">Action needed</p>
          <h3 className="text-base font-semibold text-plum capitalize mt-0.5">
            {current.platform} — {interventionTypeLabel(current.challenge_type)}
          </h3>
        </div>
        <button
          onClick={handleDismiss}
          className="text-plum/40 hover:text-plum text-lg leading-none"
          aria-label="Dismiss"
        >
          ×
        </button>
      </div>
      <p className="text-sm text-plum/70 mb-1">
        Job <span className="font-mono text-xs">{current.job_id}</span> is paused and waiting on you.
      </p>
      {current.access?.instructions && (
        <p className="text-xs text-plum/60 mb-3">{current.access.instructions}</p>
      )}
      {remaining && (
        <p className="text-xs font-semibold text-plum/50 mb-3">
          Time remaining before this times out: {remaining}
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        {current.platform === "instagram" && current.challenge_type === "AUTHENTICATION_REQUIRED" ? (
          <Button variant="primary" disabled={busy} onClick={handleInstagramLogin}>
            Log in now
          </Button>
        ) : current.platform === "amazon" && current.challenge_type === "AUTHENTICATION_REQUIRED" ? (
          <Button variant="primary" disabled={busy} onClick={handleAmazonLogin}>
            Log in now
          </Button>
        ) : (
          <Button variant="primary" disabled={busy} onClick={handleResolve}>
            I've resolved it
          </Button>
        )}
        <Button variant="secondary" disabled={busy} onClick={handleOpenActionCenter}>
          Open Action Center
        </Button>
        <Button variant="danger" disabled={busy} onClick={handleCancelJob}>
          Cancel job
        </Button>
      </div>
    </div>
  );
}
