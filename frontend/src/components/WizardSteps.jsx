import Button from "./Button.jsx";

/** A numbered step indicator ("Step N of total") plus Back/Next controls.
 * Holds no state of its own -- the parent page owns the current step and
 * passes callbacks. `nextLabel`/`nextDisabled` let the last step read
 * "Generate report" instead of "Next". */
export default function WizardSteps({ step, total, title, onBack, onNext, nextLabel, nextDisabled, nextBusy }) {
  return (
    <div className="flex items-center justify-between mb-4">
      <div>
        <p className="text-xs font-semibold uppercase tracking-wide text-plum/50">
          Step {step} of {total}
        </p>
        <h4 className="text-base font-semibold text-plum mt-0.5">{title}</h4>
      </div>
      <div className="flex gap-2">
        {step > 1 && (
          <Button variant="secondary" onClick={onBack}>
            Back
          </Button>
        )}
        <Button onClick={onNext} disabled={nextDisabled || nextBusy}>
          {nextBusy ? "Working…" : nextLabel || (step < total ? "Next" : "Finish")}
        </Button>
      </div>
    </div>
  );
}
