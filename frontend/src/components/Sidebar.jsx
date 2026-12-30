import { NavLink } from "react-router-dom";
import { NAV_ITEMS } from "../navItems.js";
import { TrendUpIcon } from "./icons.jsx";

/** Always visible on large screens; below that it slides over the page when
 * `open`. */
export default function Sidebar({ open, onClose }) {
  return (
    <>
      {open && <div className="fixed inset-0 z-30 bg-plum/40 lg:hidden" onClick={onClose} aria-hidden="true" />}
      <aside
        className={`fixed inset-y-0 left-0 z-40 w-60 shrink-0 bg-white border-r border-violet/20 overflow-y-auto px-3 py-4 transition-[transform,visibility] lg:static lg:visible lg:translate-x-0 ${
          open ? "visible translate-x-0" : "invisible -translate-x-full"
        }`}
      >
        <div className="flex items-center gap-2.5 px-2 mb-6">
          <span className="w-9 h-9 rounded-xl bg-violet-600 text-white flex items-center justify-center shrink-0">
            <TrendUpIcon aria-hidden="true" />
          </span>
          <div>
            <h1 className="text-[15px] font-bold leading-tight text-plum">DATAVANTIS AI</h1>
            <p className="text-[11px] text-muted">Data Intelligence Platform</p>
          </div>
        </div>
        <nav className="flex flex-col gap-1" aria-label="Main">
          {NAV_ITEMS.map(({ to, label, icon: Icon, end }) => (
            <NavLink
              key={to}
              to={to}
              end={end}
              className={({ isActive }) =>
                `flex items-center gap-2.5 px-3 h-10 rounded-lg text-sm transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-violet-500 ${
                  isActive ? "bg-violet-50 text-violet-700 font-semibold" : "text-muted hover:bg-lilac hover:text-plum"
                }`
              }
            >
              <Icon className="shrink-0" aria-hidden="true" />
              <span>{label}</span>
            </NavLink>
          ))}
        </nav>
      </aside>
    </>
  );
}
