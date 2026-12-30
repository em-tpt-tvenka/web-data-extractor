import { useEffect, useMemo, useState } from "react";
import Button from "./Button.jsx";
import LoadingSpinner from "./LoadingSpinner.jsx";
import Modal from "./Modal.jsx";
import { SearchInput } from "./inputs.jsx";
import EmptyState from "./EmptyState.jsx";

/** Popup listing report sections grouped by their module, exactly as the
 * backend returns them (`modules: [{module_id, name, description, sections:
 * [{section_id, name, description, available, ...}]}]`) -- nothing about
 * which sections exist is known to the frontend.
 *
 * - `selected`: section ids already in the report/wizard. With
 *   `hideSelected` they are left out (the "Add section" view); otherwise
 *   they start ticked and can be unticked (the "View more" view).
 * - `onConfirm(ids)`: the ticked ids. May return a promise; the popup shows
 *   it as busy and keeps itself open (with the error) if it rejects. */
export default function SectionPickerModal({
  open,
  title,
  modules,
  loading,
  error,
  onRetry,
  selected = [],
  hideSelected = false,
  confirmLabel = "Add sections",
  onConfirm,
  onClose,
}) {
  const [query, setQuery] = useState("");
  const [ticked, setTicked] = useState([]);
  const [busy, setBusy] = useState(false);
  const [saveError, setSaveError] = useState(null);

  useEffect(() => {
    if (!open) return;
    setQuery("");
    setSaveError(null);
    setTicked(hideSelected ? [] : [...selected]);
    // Only when the popup opens: re-ticking on every parent render would
    // undo the user's clicks.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  const groups = useMemo(() => {
    const q = query.trim().toLowerCase();
    return (modules || [])
      .map((m) => ({
        ...m,
        sections: (m.sections || []).filter(
          (s) =>
            s.available &&
            !(hideSelected && selected.includes(s.section_id)) &&
            (!q ||
              s.name.toLowerCase().includes(q) ||
              (s.description || "").toLowerCase().includes(q) ||
              m.name.toLowerCase().includes(q))
        ),
      }))
      .filter((m) => m.sections.length);
  }, [modules, query, hideSelected, selected]);

  if (!open) return null;

  const total = groups.reduce((n, m) => n + m.sections.length, 0);
  const changed = hideSelected
    ? ticked.length > 0
    : ticked.length !== selected.length || ticked.some((id) => !selected.includes(id));

  function toggle(id) {
    setTicked((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));
  }

  async function confirm() {
    setBusy(true);
    setSaveError(null);
    try {
      await onConfirm(ticked);
      onClose();
    } catch (err) {
      setSaveError(err.message || String(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal
      title={title}
      subtitle={
        hideSelected
          ? "Sections not yet in this report. Tick the ones to add."
          : "Every section available for this report type. Tick or untick to change the selection."
      }
      busy={busy}
      onClose={onClose}
      footer={
        <>
          <p className="text-xs text-coral-600 min-h-[1em]">{saveError}</p>
          <div className="flex gap-2">
            <Button variant="secondary" onClick={onClose} disabled={busy}>Cancel</Button>
            <Button onClick={confirm} disabled={busy || loading || !!error || !changed}>
              {busy
                ? "Saving…"
                : hideSelected && ticked.length
                  ? `${confirmLabel} (${ticked.length})`
                  : confirmLabel}
            </Button>
          </div>
        </>
      }
    >
      <SearchInput
        value={query}
        onChange={setQuery}
        label="Search sections"
        placeholder="Search by section name, description or category name"
        className="mb-4"
      />
        {loading ? (
          <LoadingSpinner label="Loading sections…" />
        ) : error ? (
          <EmptyState
            message={`Could not load sections: ${error}`}
            action={onRetry && <Button variant="secondary" onClick={onRetry}>Try again</Button>}
          />
        ) : total === 0 ? (
          <EmptyState
            message={
              query
                ? "No sections match your search."
                : hideSelected
                  ? "Every available section is already in this report."
                  : "No sections are configured for this report type."
            }
          />
        ) : (
          groups.map((m) => (
            <div key={m.module_id} className="mb-4 last:mb-0">
              <p className="text-[11px] font-bold uppercase tracking-wider text-muted">{m.name}</p>
              {m.description && <p className="text-xs text-muted mb-1.5">{m.description}</p>}
              <div className="rounded-lg border border-violet/15 bg-white divide-y divide-violet/10">
                {m.sections.map((s) => {
                  const on = ticked.includes(s.section_id);
                  return (
                    <label
                      key={s.section_id}
                      className={`flex items-start gap-2.5 px-3 py-2 cursor-pointer hover:bg-lavender/30 ${on ? "bg-violet/10" : ""}`}
                    >
                      <input
                        type="checkbox"
                        className="accent-violet-600 mt-0.5"
                        checked={on}
                        onChange={() => toggle(s.section_id)}
                        disabled={busy}
                      />
                      <span>
                        <span className="block text-sm font-medium text-plum">
                          {s.name}
                          {s.featured && (
                            <span className="ml-2 text-[10px] font-semibold uppercase text-violet-600">core</span>
                          )}
                        </span>
                        {s.description && <span className="block text-xs text-muted">{s.description}</span>}
                      </span>
                    </label>
                  );
                })}
              </div>
            </div>
          ))
        )}
    </Modal>
  );
}
