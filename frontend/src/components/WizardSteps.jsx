import Button from "./Button.jsx";

/** The numbered steps. A finished step can be clicked to go back to it.
 * Separate from WizardSteps so a page can keep it in view while the step's
 * content scrolls. */
export function StepIndicator({ steps, step, onStepChange }) {
  return (
    <ol className="flex items-center gap-1.5 overflow-x-auto pb-1">
      {steps.map((title, i) => {
        const n = i + 1;
        const done = n < step;
        const current = n === step;
        return (
          <li key={title} className="flex items-center gap-1.5 flex-1 last:flex-none">
            <button
              type="button"
              disabled={!done}
              onClick={() => onStepChange(n)}
              aria-current={current ? "step" : undefined}
              className="flex items-center gap-2 rounded-lg px-1 py-1 enabled:hover:bg-violet-50 focus:outline-none focus-visible:ring-2 focus-visible:ring-violet-500"
            >
              <span
                className={`flex items-center justify-center w-6 h-6 rounded-full text-xs font-bold shrink-0 ${
                  current ? "bg-violet-600 text-white" : done ? "bg-violet/30 text-violet-700" : "bg-lavender text-muted"
                }`}
              >
                {done ? "✓" : n}
              </span>
              <span className={`text-xs whitespace-nowrap ${current ? "font-semibold text-plum" : "text-muted hidden xl:inline"}`}>
                {title}
              </span>
            </button>
            {n < steps.length && <span className="h-px flex-1 min-w-[0.75rem] bg-violet/30" aria-hidden="true" />}
          </li>
        );
      })}
    </ol>
  );
}

/** The current step's content (`children`) and Back/Next. Holds no state: the
 * parent page owns `step` (1-based) and shows the StepIndicator. */
export default function WizardSteps({ steps, step, onStepChange, onFinish, finishLabel, busy, nextDisabled, children }) {
  const last = step === steps.length;
  return (
    <div>
      {children}

      <div className="flex items-center justify-between gap-2 mt-5 pt-4 border-t border-violet/15">
        <p className="text-xs text-muted">Step {step} of {steps.length}</p>
        <div className="flex gap-2">
          {step > 1 && <Button variant="secondary" disabled={busy} onClick={() => onStepChange(step - 1)}>Back</Button>}
          <Button disabled={nextDisabled || busy} onClick={last ? onFinish : () => onStepChange(step + 1)}>
            {busy ? "Working…" : last ? finishLabel : "Next"}
          </Button>
        </div>
      </div>
    </div>
  );
}
