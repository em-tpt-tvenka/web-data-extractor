import { NavLink } from "react-router-dom";
import {
  GridIcon,
  PlusCircleIcon,
  ActivityIcon,
  DatabaseIcon,
  TrendUpIcon,
  LayersIcon,
  ShieldIcon,
  SettingsIcon,
} from "./icons.jsx";

const NAV_ITEMS = [
  { to: "/", label: "Overview", icon: GridIcon, end: true },
  { to: "/new-extraction", label: "New Extraction", icon: PlusCircleIcon },
  { to: "/jobs", label: "Jobs Monitor", icon: ActivityIcon },
  { to: "/data-explorer", label: "Data Explorer", icon: DatabaseIcon },
  { to: "/analytics", label: "Analytics & Reports", icon: TrendUpIcon },
  { to: "/report-guidance", label: "Report Guidance", icon: SettingsIcon },
  { to: "/platforms", label: "Platforms", icon: LayersIcon },
  { to: "/captcha", label: "CAPTCHA & Access", icon: ShieldIcon },
];

export default function Sidebar() {
  return (
    <aside className="w-56 shrink-0 bg-lavender/60 border-r border-violet/20 h-screen overflow-y-auto px-3 py-4">
      <div className="text-[11px] font-semibold tracking-widest text-plum/60 px-3 mb-2">
        WORKSPACE
      </div>
      <nav className="flex flex-col gap-0.5">
        {NAV_ITEMS.map(({ to, label, icon: Icon, end }) => (
          <NavLink
            key={to}
            to={to}
            end={end}
            className={({ isActive }) =>
              `flex items-center gap-2.5 px-3 py-2 rounded-lg text-sm transition-colors ${
                isActive
                  ? "bg-ivory text-plum font-semibold shadow-sm"
                  : "text-plum/70 hover:bg-ivory/60"
              }`
            }
          >
            <Icon className="shrink-0" />
            <span>{label}</span>
          </NavLink>
        ))}
      </nav>
    </aside>
  );
}
