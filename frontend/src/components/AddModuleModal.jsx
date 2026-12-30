import { useEffect, useState } from "react";
import Button from "./Button.jsx";
import Modal from "./Modal.jsx";
import { Field, TextArea, TextInput } from "./inputs.jsx";
import { PlusCircleIcon, SparkleIcon } from "./icons.jsx";
import { buildCustomModule, createCustomModule, refineModuleName, suggestModules } from "../api/reports.js";

function fmt(value, unit = "") {
  if (value === null || value === undefined || value === "") return "—";
  if (typeof value === "number") {
    const n = Number.isInteger(value) ? value.toLocaleString() : value.toLocaleString(undefined, { maximumFractionDigits: 2 });
    return unit === "%" || unit === "pp" ? `${n}${unit}` : unit ? `${n} ${unit}` : n;
  }
  return String(value);
}

/**
 * "+ Add module": the user types the module they want and what it should
 * analyse. "Preview" builds the module on the backend (keywords, metrics,
 * data fields, report layout) and runs it on the scraped data
 * (POST /reports/library/build); "Add module" saves it after the backend
 * validates it against the data again (POST /reports/library/create) and
 * hands the saved section to `onAdd`.
 *
 * Props: open, reportType or domain, onAdd(section) -> Promise, onClose.
 */
export default function AddModuleModal({ open, reportType, domain, onAdd, onClose }) {
  const [name, setName] = useState("");
  const [goal, setGoal] = useState("");
  const [preview, setPreview] = useState(null);
  const [previewFor, setPreviewFor] = useState("");
  const [busy, setBusy] = useState(null); // "preview" | "add" | null
  const [error, setError] = useState(null);
  // "Add section": shown only when the module fits no existing section.
  const [sectionMode, setSectionMode] = useState(false);
  const [sectionName, setSectionName] = useState("");
  const [sectionDesc, setSectionDesc] = useState("");
  // New-idea suggestions (LLM, grounded in the scraped data): click one to
  // fill the name/goal fields with it.
  const [ideas, setIdeas] = useState([]);
  const [ideasLoading, setIdeasLoading] = useState(false);
  // Improvised variants of what's typed (same topic, sharper name/goal),
  // fetched when Preview is clicked.
  const [variants, setVariants] = useState([]);
  const [variantsFor, setVariantsFor] = useState("");
  const [variantsLoading, setVariantsLoading] = useState(false);

  useEffect(() => {
    if (!open) return;
    setName("");
    setGoal("");
    setPreview(null);
    setPreviewFor("");
    setError(null);
    setSectionMode(false);
    setSectionName("");
    setSectionDesc("");
    setIdeas([]);
    setIdeasLoading(true);
    setVariants([]);
    setVariantsFor("");
    let cancelled = false;
    suggestModules({ reportType, domain })
      .then((res) => { if (!cancelled) setIdeas(res?.suggestions || []); })
      .catch(() => { if (!cancelled) setIdeas([]); })
      .finally(() => { if (!cancelled) setIdeasLoading(false); });
    return () => { cancelled = true; };
  }, [open, reportType, domain]);

  function pickIdea(idea) {
    setName(idea.name);
    setGoal(idea.goal);
    setPreview(null);
    setPreviewFor("");
    setError(null);
    setVariants([]);
    setVariantsFor("");
  }

  const body = { name: name.trim(), goal: goal.trim(), ...(reportType ? { report_type: reportType } : { domain }) };
  const key = `${body.name}|${body.goal}`;
  const fresh = preview && previewFor === key;
  const ok = fresh && preview.preview?.status === "ok";
  const placement = fresh ? preview.placement : null;
  // The module is valid and has data, but belongs to no existing section.
  const needsSection = ok && !placement;
  const variantsFresh = variantsFor === key;

  async function runPreview() {
    setBusy("preview");
    setError(null);
    setSectionMode(false);
    try {
      setPreview(await buildCustomModule(body));
      setPreviewFor(key);
    } catch (err) {
      setPreview(null);
      setError(err.message);
    } finally {
      setBusy(null);
    }
    setVariants([]);
    setVariantsLoading(true);
    const requestKey = key;
    try {
      const res = await refineModuleName(body);
      setVariants(res?.variants || []);
    } catch {
      setVariants([]);
    } finally {
      setVariantsFor(requestKey);
      setVariantsLoading(false);
    }
  }

  async function add() {
    setBusy("add");
    setError(null);
    try {
      const saved = await createCustomModule(
        sectionMode
          ? { ...body, new_section: { name: sectionName.trim(), description: sectionDesc.trim() } }
          : body
      );
      await onAdd?.(saved);
      onClose();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(null);
    }
  }

  if (!open) return null;
  const def = preview?.definition || {};
  const pv = preview?.preview || {};
  const metrics = def.metrics_to_calculate || def.metrics || [];
  const fields = def.data_fields_needed || def.required_fields || [];

  return (
    <Modal
      title="Add module"
      subtitle="Name the analysis you want. It is checked against your scraped data and added to the most related existing section. If no section fits, you can add a new section for it."
      busy={!!busy}
      onClose={onClose}
      bodyClassName="overflow-y-auto px-5 py-4 space-y-3"
      footer={
        <>
          <p className={`text-xs ${/^incorrect (module|section)$/i.test(error || "") ? "font-semibold text-coral-600 text-sm" : "text-coral-600"}`}>
            {error}
          </p>
          <div className="flex gap-2 shrink-0">
            <Button variant="secondary" disabled={!!busy || body.name.length < 3} onClick={runPreview}>
              {busy === "preview" ? "Building…" : fresh ? "Preview again" : "Preview"}
            </Button>
            {sectionMode && needsSection ? (
              <>
                <Button variant="secondary" disabled={!!busy} onClick={() => setSectionMode(false)}>
                  Back
                </Button>
                <Button disabled={!!busy || sectionName.trim().length < 3} onClick={add}>
                  {busy === "add" ? "Adding…" : (<><PlusCircleIcon /> Add section & module</>)}
                </Button>
              </>
            ) : (
              <>
                <Button
                  variant="secondary"
                  disabled={!!busy || !needsSection}
                  onClick={() => {
                    setError(null);
                    setSectionMode(true);
                  }}
                  title={!needsSection ? "Available when the module isn't related to any existing section" : undefined}
                >
                  <PlusCircleIcon /> Add section
                </Button>
                <Button
                  disabled={!!busy || !ok || !placement}
                  onClick={add}
                  title={!ok ? "Preview the module first" : !placement ? "Add a new section for this module" : undefined}
                >
                  {busy === "add" ? "Adding…" : (<><PlusCircleIcon /> Add module</>)}
                </Button>
              </>
            )}
          </div>
        </>
      }
    >
        <Field label="Module name" htmlFor="module-module-name" required className="!mb-0">
          <TextInput
            id="module-module-name"
            value={name}
            maxLength={80}
            onChange={(e) => setName(e.target.value)}
            placeholder="e.g. Battery life, Warranty claims, Size & fit"
            data-autofocus
          />
        </Field>
        <Field label="What should it analyse? (optional)" htmlFor="module-what-should-it-analyse-optional" className="!mb-0">
          <TextArea
            id="module-what-should-it-analyse-optional"
            value={goal}
            maxLength={600}
            onChange={(e) => setGoal(e.target.value)}
            placeholder="e.g. How customers feel about battery and charging, compared by brand"
          />
          <p className="text-xs text-muted mt-1">
            Mention a comparison if you want one: by brand, platform, product, month or country
            (pricing reports: brand, platform, seller or category).
          </p>
        </Field>

        {(ideasLoading || ideas.length > 0) && (
          <div>
            <p className="flex items-center gap-1 text-xs font-medium text-muted mb-1.5">
              <SparkleIcon width={13} height={13} /> New ideas from your scraped data
            </p>
            {ideasLoading ? (
              <p className="text-xs text-muted">Looking for ideas not covered yet…</p>
            ) : (
              <div className="flex flex-wrap gap-1.5">
                {ideas.map((idea, i) => (
                  <button
                    key={i}
                    type="button"
                    title={idea.goal}
                    onClick={() => pickIdea(idea)}
                    className="rounded-full border border-violet/25 bg-violet/5 px-2.5 py-1 text-xs text-plum/80 hover:bg-violet/15 hover:border-violet/40 transition-colors"
                  >
                    {idea.name}
                  </button>
                ))}
              </div>
            )}
          </div>
        )}

        {(variantsLoading || (variantsFresh && variants.length > 0)) && (
          <div>
            <p className="flex items-center gap-1 text-xs font-medium text-muted mb-1.5">
              <SparkleIcon width={13} height={13} /> Improvised names for this module
            </p>
            {variantsLoading ? (
              <p className="text-xs text-muted">Sharpening this idea against your scraped data…</p>
            ) : (
              <div className="flex flex-wrap gap-1.5">
                {variants.map((variant, i) => (
                  <button
                    key={i}
                    type="button"
                    title={variant.goal}
                    onClick={() => pickIdea(variant)}
                    className="rounded-full border border-violet/25 bg-violet/5 px-2.5 py-1 text-xs text-plum/80 hover:bg-violet/15 hover:border-violet/40 transition-colors"
                  >
                    {variant.name}
                  </button>
                ))}
              </div>
            )}
          </div>
        )}

        {fresh && (
          <div className="rounded-xl border border-violet/15 bg-white p-3 space-y-2">
            <div className="flex items-center justify-between gap-2">
              <p className="text-sm font-semibold text-plum">{preview.name}</p>
              <span className={`rounded-full px-2 py-0.5 text-xs font-semibold ${
                ok ? "bg-emerald-100 text-emerald-700" : "bg-amber-100 text-amber-700"}`}
              >
                {ok ? "Data found" : "Not enough data"}
              </span>
            </div>
            {preview.kind === "library" && (
              <p className="text-xs text-muted">This matches the built-in “{preview.name}” analysis, which will be used.</p>
            )}
            {!ok && <p className="text-xs text-amber-700">{pv.reason}</p>}
            {ok && placement && (
              <p className="text-xs text-emerald-700">
                Will be added to the <span className="font-semibold">{placement.name}</span> section
                {preview.confidence && <span className="text-emerald-700/70"> ({preview.confidence} confidence match)</span>}.
              </p>
            )}
            {needsSection && (
              <p className="text-xs text-amber-700">
                This module isn&apos;t related to any existing section. Use <span className="font-semibold">Add
                section</span> to create a new section for it.
              </p>
            )}
            {ok && preview.related_modules?.length > 0 && (
              <p className="text-xs text-amber-700">
                <span className="font-semibold">Similar existing modules:</span>{" "}
                {preview.related_modules.map((m) => m.name).join(", ")} — consider reusing one instead of
                creating a near-duplicate.
              </p>
            )}
            {ok && preview.guidance_references?.length > 0 && (
              <p className="text-xs text-violet-700">
                <span className="font-semibold">Matches guided report section(s):</span>{" "}
                {preview.guidance_references.join(", ")}
              </p>
            )}

            {def.keywords && (
              <p className="text-xs text-plum/65">
                <span className="font-semibold text-plum/80">Looks for:</span>{" "}
                {def.keywords.map((k) => k.replace(/\*$/, "")).join(", ")}
                {def.group_label && <> · <span className="font-semibold text-plum/80">compared by</span> {def.group_label.toLowerCase()}</>}
              </p>
            )}
            <div className="flex flex-wrap gap-1">
              {metrics.map((m) => (
                <span key={m.metric_id} title={m.description} className="rounded-md bg-lavender/50 px-1.5 py-0.5 text-xs text-plum/75">
                  {m.label}
                </span>
              ))}
            </div>
            <p className="text-xs text-muted">
              <span className="font-semibold text-plum/75">Data fields:</span>{" "}
              {fields.map((f) => `${f.label}${pv.coverage?.[f.field] !== undefined ? ` (${pv.coverage[f.field]}% of records)` : ""}`).join(", ")}
            </p>

            {ok && (
              <>
                <p className="text-xs text-muted">Preview on all scraped data ({pv.records_analysed?.toLocaleString()} records):</p>
                <div className="grid grid-cols-2 sm:grid-cols-5 gap-1.5">
                  {pv.kpis.map((k) => (
                    <div key={k.metric_id} className="rounded-lg border border-violet/10 bg-ivory px-2 py-1.5">
                      <p className="text-xs text-muted">{k.label}</p>
                      <p className="text-sm font-semibold text-plum">{fmt(k.value, k.unit)}</p>
                    </div>
                  ))}
                </div>
                {pv.table?.rows?.length > 0 && (
                  <div className="overflow-x-auto">
                    <table className="w-full text-xs text-plum">
                      <thead>
                        <tr className="text-left text-muted">
                          {pv.table.columns.map((c) => <th key={c} className="py-1 pr-2 font-medium">{c}</th>)}
                        </tr>
                      </thead>
                      <tbody>
                        {pv.table.rows.map((row, i) => (
                          <tr key={i} className="border-t border-violet/10">
                            {row.map((v, j) => <td key={j} className="py-1 pr-2">{fmt(v)}</td>)}
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
                {pv.insights?.length > 0 && (
                  <ul className="list-disc pl-4 text-xs text-plum/70 space-y-0.5">
                    {pv.insights.map((t, i) => <li key={i}>{t}</li>)}
                  </ul>
                )}
                <p className="text-xs text-muted">
                  In a report it is recalculated on that report&apos;s filters, with KPI tiles, a table, a chart and key findings.
                </p>
              </>
            )}
          </div>
        )}

      {needsSection && sectionMode && (
        <div className="rounded-xl border border-violet/25 bg-lilac p-4">
          <p className="text-sm font-semibold text-plum">New section</p>
          <p className="text-xs text-muted">
            The section is created with “{preview.name}” as its first module. A section can&apos;t be
            added without a module.
          </p>
          <Field label="Section name" htmlFor="module-section-name" required className="!mb-0">
            <TextInput
            id="module-section-name"
              value={sectionName}
              maxLength={80}
              onChange={(e) => setSectionName(e.target.value)}
              placeholder="e.g. Product quality, Environmental impact"
              autoFocus
            />
          </Field>
          <Field label="Description (optional)" htmlFor="module-description-optional" className="!mb-0">
            <TextInput
            id="module-description-optional"
              value={sectionDesc}
              maxLength={400}
              onChange={(e) => setSectionDesc(e.target.value)}
              placeholder="What the modules in this section analyse"
            />
          </Field>
        </div>
      )}
    </Modal>
  );
}
