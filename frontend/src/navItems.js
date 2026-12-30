import {
  GridIcon, PlusCircleIcon, ActivityIcon, DatabaseIcon, TrendUpIcon, LayersIcon, ShieldIcon, SettingsIcon,
} from "./components/icons.jsx";

export const NAV_ITEMS = [
  { to: "/", label: "Overview", icon: GridIcon, end: true },
  { to: "/new-extraction", label: "New Extraction", icon: PlusCircleIcon },
  { to: "/jobs", label: "Jobs Monitor", icon: ActivityIcon },
  { to: "/data-explorer", label: "Data Explorer", icon: DatabaseIcon },
  { to: "/analytics", label: "Analytics & Reports", icon: TrendUpIcon },
  { to: "/report-guidance", label: "Report Guidance", icon: SettingsIcon },
  { to: "/platforms", label: "Platforms", icon: LayersIcon },
  { to: "/captcha", label: "CAPTCHA & Access", icon: ShieldIcon },
];
