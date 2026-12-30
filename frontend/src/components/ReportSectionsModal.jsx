import { useCallback, useEffect, useState } from "react";
import Button from "./Button.jsx";
import LoadingSpinner from "./LoadingSpinner.jsx";
import EmptyState from "./EmptyState.jsx";
import Modal from "./Modal.jsx";
import SectionPickerModal from "./SectionPickerModal.jsx";
import AddModuleModal from "./AddModuleModal.jsx";
import { PlusCircleIcon } from "./icons.jsx";
import {
  addReportSections,
  getReportSections,
  regenerateReport,
  removeReportSection,
} from "../api/reports.js";

/** A generated report's sections, read from and saved to the backend
 * (GET/POST/DELETE /reports/{id}/sections). Changes are stored right away;
 * the files are rebuilt with "Regenerate" (POST /reports/{id}/regenerate). */
export default function ReportSectionsModal({ reportId, onClose, onChanged }) {
  const [config, setConfig] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [actionError, setActionError] = useState(null);
  const [removing, setRemoving] = useState(null);
  const [pickerOpen, setPickerOpen] = useState(false);
  const [creating, setCreating] = useState(false);
  const [regenerating, setRegenerating] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setConfig(await getReportSections(reportId));
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  }, [reportId]);

  useEffect(() => {
    load();
  }, [load]);

  async function handleRemove(sectionId) {
    setRemoving(sectionId);
    setActionError(null);
    try {
      setConfig(await removeReportSection(reportId, sectionId));
      onChanged?.();
    } catch (err) {
      setActionError(err.message);
    } finally {
      setRemoving(null);
    }
  }

  async function handleAdd(ids) {
    const result = await addReportSections(reportId, ids);
    setConfig(result);
    if (result.skipped_duplicates?.length) {
      setActionError(`Already in the report, skipped: ${result.skipped_duplicates.join(", ")}`);
    } else {
      setActionError(null);
    }
    onChanged?.();
  }

  async function handleRegenerate() {
    setRegenerating(true);
    setActionError(null);
    try {
      await regenerateReport(reportId);
      onChanged?.();
      onClose();
    } catch (err) {
      setActionError(err.message);
      setRegenerating(false);
    }
  }

  const sections = config?.sections || [];
  // Picker data: the report-type's modules, minus sections already added.
  const pickerModules = config?.modules || [];
  const addedIds = sections.map((s) => s.section_id);

  return (
    <>
      <Modal
        title="Report sections"
        subtitle={reportId}
        onClose={onClose}
        footer={
          <>
            <p className="text-xs text-coral-600">{actionError}</p>
            <div className="flex gap-2">
              <Button disabled={loading || !!error} onClick={() => setCreating(true)}>
                <PlusCircleIcon /> Add module
              </Button>
              <Button
                variant="secondary"
                disabled={loading || !!error}
                onClick={() => {
                  // Re-read the catalog so sections added since the popup
                  // opened are offered too.
                  load();
                  setPickerOpen(true);
                }}
              >
                Choose existing
              </Button>
              <Button disabled={loading || !!error || regenerating || !sections.length} onClick={handleRegenerate}>
                {regenerating ? "Starting…" : "Regenerate report"}
              </Button>
            </div>
          </>
        }
      >
        {loading ? (
          <LoadingSpinner label="Loading report sections…" />
        ) : error ? (
          <EmptyState
            message={`Could not load this report's sections: ${error}`}
            action={<Button variant="secondary" onClick={load}>Try again</Button>}
          />
        ) : sections.length === 0 ? (
          <EmptyState message="This report has no sections yet. Add one below." />
        ) : (
          <ol className="rounded-lg border border-violet/15 bg-white divide-y divide-violet/10">
            {sections.map((s, i) => (
              <li key={s.section_id} className="flex items-start justify-between gap-3 px-3 py-2">
                <div>
                  <p className="text-sm font-medium text-plum">
                    <span className="text-muted mr-1.5">{i + 1}.</span>
                    {s.name}
                    {s.missing_from_catalog && (
                      <span className="ml-2 text-[10px] font-semibold uppercase text-coral-600">removed from catalog</span>
                    )}
                    {!s.missing_from_catalog && !s.available && (
                      <span className="ml-2 text-[10px] font-semibold uppercase text-coral-600">inactive</span>
                    )}
                  </p>
                  <p className="text-xs text-muted">
                    {s.module_name ? `${s.module_name} — ` : ""}
                    {s.description}
                  </p>
                </div>
                <Button
                  size="sm"
                  variant="danger"
                  disabled={removing !== null || sections.length === 1}
                  title={sections.length === 1 ? "A report needs at least one section" : undefined}
                  onClick={() => handleRemove(s.section_id)}
                >
                  {removing === s.section_id ? "Removing…" : "Remove"}
                </Button>
              </li>
            ))}
          </ol>
        )}
        {config?.needs_regeneration && (
          <p className="text-xs text-coral-600 mt-3">
            Sections changed since the files were generated. Regenerate to apply them.
          </p>
        )}
      </Modal>

      <SectionPickerModal
        open={pickerOpen}
        title="Add sections to this report"
        modules={pickerModules}
        loading={loading}
        error={error}
        onRetry={load}
        selected={addedIds}
        hideSelected
        confirmLabel="Add"
        onConfirm={handleAdd}
        onClose={() => setPickerOpen(false)}
      />

      <AddModuleModal
        open={creating}
        domain={config?.domain || "review"}
        onClose={() => setCreating(false)}
        onAdd={(added) => handleAdd([added.section_id])}
      />
    </>
  );
}
