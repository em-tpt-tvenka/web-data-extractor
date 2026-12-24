import { useEffect, useMemo, useRef, useState } from "react";
import Badge from "./Badge.jsx";
import {
  SearchIcon, TrendUpIcon, UsersIcon, TargetIcon, TrophyIcon,
  ListCheckIcon, TagIcon, ChatBubblesIcon, LayersIcon, ChevronDownIcon,
} from "./icons.jsx";

/** Per-module (category) icon + accent colour, keyed by the backend's
 * module_id (report_modules collection -- see app/reporting/catalog/
 * migrations.py's _MODULES_0001/LIBRARY_CATEGORIES). Purely a presentation
 * mapping: an unrecognised module_id (a future catalog addition) still
 * renders correctly via DEFAULT_STYLE, just without a bespoke icon/colour. */
const MODULE_STYLE = {
  core_review_insights: { icon: TrendUpIcon, decoration: SearchIcon, chip: "bg-violet/15 text-violet", glow: "text-violet" },
  social_engagement: { icon: UsersIcon, decoration: ChatBubblesIcon, chip: "bg-teal-50 text-teal-600", glow: "text-teal-500" },
  market_strategy: { icon: TargetIcon, decoration: TrophyIcon, chip: "bg-amber-50 text-amber-600", glow: "text-amber-500" },
  actions: { icon: ListCheckIcon, decoration: ListCheckIcon, chip: "bg-emerald-50 text-emerald-600", glow: "text-emerald-500" },
  pricing_availability: { icon: TagIcon, decoration: TagIcon, chip: "bg-sky-50 text-sky-600", glow: "text-sky-500" },
};
const DEFAULT_STYLE = { icon: LayersIcon, decoration: LayersIcon, chip: "bg-plum/10 text-plum/70", glow: "text-plum" };
const styleFor = (moduleId) => MODULE_STYLE[moduleId] || DEFAULT_STYLE;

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
      <div className="flex items-center gap-3 mb-3">
        <div className="relative flex-1">
          <SearchIcon className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-plum/40" />
          <input
            type="text"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search sections or categories…"
            className="w-full rounded-lg border border-violet/25 bg-white pl-9 pr-3 py-1.5 text-sm text-plum focus:outline-none focus:ring-2 focus:ring-violet/40"
          />
        </div>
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

      {groups.length === 0 && (
        <p className="text-xs text-plum/40 px-1 py-2">No sections match your search.</p>
      )}

      <div className="flex flex-col gap-3">
        {groups.map((m) => {
          const ids = allIds(m);
          const count = ids.filter((id) => selectedSet.has(id)).length;
          const expanded = isOpen(m);
          const style = styleFor(m.module_id);
          const Icon = style.icon;
          const Decoration = style.decoration;
          return (
            <div
              key={keyOf(m)}
              className="relative overflow-hidden rounded-xl border border-violet/15 bg-white"
            >
              <Decoration
                aria-hidden="true"
                className={`pointer-events-none absolute -right-3 -top-3 opacity-[0.07] ${style.glow}`}
                width={84}
                height={84}
                strokeWidth={1.2}
              />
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
                className={`relative flex items-center gap-3 px-3.5 py-3 cursor-pointer select-none hover:bg-lavender/30 ${
                  count ? "bg-violet/5" : ""
                }`}
              >
                <ChevronDownIcon
                  className={`text-plum/40 shrink-0 transition-transform ${expanded ? "" : "-rotate-90"}`}
                  aria-hidden="true"
                />
                <TriStateCheckbox
                  checked={count === ids.length}
                  indeterminate={count > 0 && count < ids.length}
                  onChange={() => toggleModule(m)}
                  ariaLabel={`Select all sections in ${m.name}`}
                />
                <span className={`flex items-center justify-center w-9 h-9 rounded-lg shrink-0 ${style.chip}`}>
                  <Icon aria-hidden="true" />
                </span>
                <span className="flex-1 min-w-0">
                  <span className="flex items-center gap-2 flex-wrap">
                    <span className="text-sm font-semibold uppercase tracking-wide text-plum">{m.name}</span>
                    <Badge>{count} / {ids.length} selected</Badge>
                  </span>
                  {m.description && <span className="block text-xs text-plum/50 mt-0.5">{m.description}</span>}
                </span>
              </div>

              {expanded && (
                <div className="relative bg-lavender/10 border-t border-violet/10 divide-y divide-violet/10">
                  {m.shown.map((s) => (
                    <label
                      key={s.section_id}
                      className={`flex items-start gap-2.5 pl-16 pr-3.5 py-2 cursor-pointer hover:bg-lavender/30 ${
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
