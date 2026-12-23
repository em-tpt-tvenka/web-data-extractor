import { useEffect, useMemo, useRef, useState } from "react";

/** A checkbox that can also show the "some selected" (indeterminate) state. */
function TriStateCheckbox({ checked, indeterminate, onChange, ariaLabel }) {
  const ref = useRef(null);
  useEffect(() => {
    if (ref.current) ref.current.indeterminate = indeterminate;
  }, [indeterminate]);
  return (
    <input
      ref={ref}
      type="checkbox"
      className="accent-violet mt-0.5 shrink-0"
      checked={checked}
      onChange={onChange}
      onClick={(e) => e.stopPropagation()}
      aria-label={ariaLabel}
    />
  );
}

/** Report sections grouped by their module (category), shown in the page.
 *
 * Each module is a collapsible row: the arrow (or the row) opens it to show
 * its sections; the module's checkbox selects or clears all of its sections at
 * once, and each section can still be ticked or unticked on its own. The
 * module checkbox shows a dash when only some of its sections are selected.
 * A search opens every module that has a matching section and shows only the
 * matches.
 *
 * `modules`: [{ module_id, name, description, sections: [{ section_id, name,
 * description }] }]. `selected` / `onChange`: the array of selected
 * section_ids. */
export default function ModuleSectionGroups({ modules, selected, onChange, revealSectionId }) {
  const [query, setQuery] = useState("");
  const [open, setOpen] = useState(() => new Set());
  const selectedSet = useMemo(() => new Set(selected), [selected]);

  // Open the module (category) containing `revealSectionId`, e.g. a module
  // that was just added, once it shows up in `modules`.
  useEffect(() => {
    if (!revealSectionId) return;
    const m = modules.find((x) => x.sections.some((s) => s.section_id === revealSectionId));
    if (m) setOpen((prev) => new Set(prev).add(m.module_id || m.name));
  }, [revealSectionId, modules]);

  const q = query.trim().toLowerCase();
  const groups = useMemo(() => {
    return modules
      .map((m) => {
        const moduleMatches = q && m.name.toLowerCase().includes(q);
        const sections = !q || moduleMatches
          ? m.sections
          : m.sections.filter(
            (s) => s.name.toLowerCase().includes(q) || (s.description || "").toLowerCase().includes(q)
          );
        return { ...m, shown: sections };
      })
      .filter((m) => m.shown.length);
  }, [modules, q]);

  const allIds = (m) => m.sections.map((s) => s.section_id);
  const keyOf = (m) => m.module_id || m.name;
  const isOpen = (m) => Boolean(q) || open.has(keyOf(m));

  function toggleOpen(m) {
    setOpen((prev) => {
      const next = new Set(prev);
      const k = keyOf(m);
      next.has(k) ? next.delete(k) : next.add(k);
      return next;
    });
  }

  function toggleModule(m) {
    const ids = allIds(m);
    const allOn = ids.every((id) => selectedSet.has(id));
    if (allOn) {
      onChange(selected.filter((id) => !ids.includes(id)));
    } else {
      onChange([...selected, ...ids.filter((id) => !selectedSet.has(id))]);
      // Open it so the user sees what was selected and can untick some.
      setOpen((prev) => new Set(prev).add(keyOf(m)));
    }
  }

  function toggleSection(id) {
    onChange(selectedSet.has(id) ? selected.filter((x) => x !== id) : [...selected, id]);
  }

  const allOpen = groups.length > 0 && groups.every((m) => open.has(keyOf(m)));

  return (
    <div>
      <div className="flex items-center gap-3 mb-1.5">
        <input
          type="text"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Search sections or categories…"
          className="flex-1 rounded-lg border border-violet/25 bg-white px-3 py-1.5 text-sm text-plum focus:outline-none focus:ring-2 focus:ring-violet/40"
        />
        {!q && groups.length > 0 && (
          <button
            type="button"
            onClick={() => setOpen(allOpen ? new Set() : new Set(groups.map(keyOf)))}
            className="text-xs font-semibold text-violet hover:underline shrink-0"
          >
            {allOpen ? "Collapse all" : "Expand all"}
          </button>
        )}
      </div>

      <div className="rounded-lg border border-violet/15 bg-white divide-y divide-violet/10">
        {groups.length === 0 && (
          <p className="text-xs text-plum/40 px-3 py-2">No sections match your search.</p>
        )}
        {groups.map((m) => {
          const ids = allIds(m);
          const count = ids.filter((id) => selectedSet.has(id)).length;
          const expanded = isOpen(m);
          return (
            <div key={keyOf(m)}>
              <div
                role="button"
                tabIndex={0}
                aria-expanded={expanded}
                onClick={() => toggleOpen(m)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    toggleOpen(m);
                  }
                }}
                className={`flex items-start gap-2.5 px-3 py-2 cursor-pointer select-none hover:bg-lavender/30 ${
                  count ? "bg-violet/5" : ""
                }`}
              >
                <span
                  className={`mt-0.5 text-plum/50 text-xs transition-transform ${expanded ? "rotate-90" : ""}`}
                  aria-hidden="true"
                >
                  ▶
                </span>
                <TriStateCheckbox
                  checked={count === ids.length}
                  indeterminate={count > 0 && count < ids.length}
                  onChange={() => toggleModule(m)}
                  ariaLabel={`Select all sections in ${m.name}`}
                />
                <span className="flex-1 min-w-0">
                  <span className="flex items-center gap-2">
                    <span className="text-sm font-semibold uppercase tracking-wide text-plum">{m.name}</span>
                    <span className="text-[11px] text-plum/50">
                      {count}/{ids.length} selected
                    </span>
                  </span>
                  {m.description && <span className="block text-xs text-plum/50">{m.description}</span>}
                </span>
              </div>

              {expanded && (
                <div className="bg-lavender/10 border-t border-violet/10 divide-y divide-violet/10">
                  {m.shown.map((s) => (
                    <label
                      key={s.section_id}
                      className={`flex items-start gap-2.5 pl-12 pr-3 py-1.5 cursor-pointer hover:bg-lavender/30 ${
                        selectedSet.has(s.section_id) ? "bg-violet/10" : ""
                      }`}
                    >
                      <input
                        type="checkbox"
                        className="accent-violet mt-0.5 shrink-0"
                        checked={selectedSet.has(s.section_id)}
                        onChange={() => toggleSection(s.section_id)}
                      />
                      <span>
                        <span className="block text-sm text-plum">{s.name}</span>
                        {s.description && <span className="block text-xs text-plum/50">{s.description}</span>}
                      </span>
                    </label>
                  ))}
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}
