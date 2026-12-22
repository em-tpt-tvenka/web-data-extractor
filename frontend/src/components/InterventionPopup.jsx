import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import Button from "./Button.jsx";
import { dismiss, isDismissed } from "../lib/interventionDismissal.js";
import { interventionTypeLabel, remainingTime } from "../lib/interventionLabels.js";

/** A one-at-a-time toast for a newly-seen active intervention (login wall,
 * OTP prompt, CAPTCHA, ...). Shown once per challenge_id -- dismissing it
 * only hides the toast locally; the request stays fully live and actionable
 * from the CAPTCHA & Access page (the persistent Action Center), which is
 * the only place with action buttons (Log in now / Verify now / Resolved /
 * Cancel job) -- this toast is just a heads-up, so it stays simple. */
export default function InterventionPopup({ interventions }) {
  const navigate = useNavigate();
  const [, setTick] = useState(0);

  // Not memoized: must recompute on every render (including the dismiss
  // button's own setTick-triggered one), since isDismissed() reads
  // localStorage state that dismiss() just changed -- the "interventions"
  // prop reference itself doesn't change until the next poll, so a memo
  // keyed only on it would keep showing an already-dismissed toast until
  // then.
  const current = interventions.find((c) => !isDismissed(c.challenge_id));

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

  function handleOpenActionCenter() {
    dismiss(current.challenge_id);
    navigate("/captcha");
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
        <Button variant="primary" onClick={handleOpenActionCenter}>
          Open Action Center
        </Button>
        <Button variant="secondary" onClick={handleDismiss}>
          Dismiss
        </Button>
      </div>
    </div>
  );
}
