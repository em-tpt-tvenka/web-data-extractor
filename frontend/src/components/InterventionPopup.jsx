import { useState } from "react";
import { useNavigate } from "react-router-dom";
import Button from "./Button.jsx";
import LiveText from "./LiveText.jsx";
import { CloseButton } from "./Modal.jsx";
import { platformLabel } from "../lib/labels.js";
import { dismiss, isDismissed } from "../lib/interventionDismissal.js";
import { interventionTypeLabel, remainingTime } from "../lib/interventionLabels.js";

function timeLeft(deadlineAt) {
  const left = remainingTime(deadlineAt);
  if (!left) return "Waiting for you";
  return left === "expired" ? "The waiting time has run out" : `Times out in ${left}`;
}

/** A one-at-a-time toast for a newly-seen active intervention (login wall,
 * OTP prompt, CAPTCHA, ...). Shown once per challenge_id -- dismissing it
 * only hides the toast locally; the request stays fully live and actionable
 * from the CAPTCHA & Access page, which has the instructions and the action
 * buttons -- this toast is just a heads-up. On large screens it sits at the
 * end of the sidebar, where it covers none of the page. */
export default function InterventionPopup({ interventions }) {
  const navigate = useNavigate();
  const [, rerender] = useState(0);

  // Not memoized: isDismissed() reads localStorage, which dismiss() changes
  // without changing the `interventions` prop.
  const current = interventions.find((c) => !isDismissed(c.challenge_id));
  if (!current) return null;

  function handleDismiss() {
    dismiss(current.challenge_id);
    rerender((n) => n + 1);
  }

  return (
    <div
      role="status"
      className="fixed bottom-4 right-4 lg:right-auto lg:left-2 z-[900] w-[320px] lg:w-56 max-w-[calc(100vw-2rem)] rounded-xl bg-white border border-violet/30 border-l-4 border-l-coral shadow-xl shadow-plum/20 pl-4 pr-3 py-3"
    >
      <div className="flex items-start justify-between gap-2">
        <div>
          <p className="text-xs font-semibold text-coral-600">Action needed</p>
          <h3 className="text-sm font-semibold text-plum mt-0.5">
            {platformLabel(current.platform)}: {interventionTypeLabel(current.challenge_type)}
          </h3>
          <p className="text-xs text-muted mt-0.5 tabular-nums">
            Job paused. <LiveText render={() => timeLeft(current.wait_deadline_at)} />.
          </p>
        </div>
        <CloseButton label="Dismiss" onClick={handleDismiss} />
      </div>
      <Button
        size="sm"
        className="mt-2.5"
        onClick={() => {
          dismiss(current.challenge_id);
          navigate("/captcha");
        }}
      >
        Resolve it
      </Button>
    </div>
  );
}
