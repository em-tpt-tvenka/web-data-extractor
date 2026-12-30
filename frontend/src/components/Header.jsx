import { useState } from "react";
import { useLocation } from "react-router-dom";
import { NAV_ITEMS } from "../navItems.js";
import { usePolling } from "../lib/usePolling.js";
import NotificationBell from "./NotificationBell.jsx";
import { MenuIcon } from "./icons.jsx";

const HEALTH = {
  checking: { text: "Checking…", dot: "bg-muted", cls: "text-muted" },
  online: { text: "API online", dot: "bg-emerald-500", cls: "text-emerald-700" },
  down: { text: "API down", dot: "bg-red-500", cls: "text-red-700" },
};

export default function Header({ interventions, onMenu }) {
  const [health, setHealth] = useState("checking");
  const { pathname } = useLocation();
  const section = NAV_ITEMS.find((n) => (n.end ? n.to === pathname : pathname.startsWith(n.to)))?.label;

  usePolling(async () => {
    try {
      const res = await fetch("/health");
      setHealth((await res.json()).status === "ok" ? "online" : "down");
    } catch {
      setHealth("down");
    }
  }, 30000);

  const { text, dot, cls } = HEALTH[health];
  return (
    <header className="flex items-center justify-between gap-3 bg-white border-b border-violet/20 px-4 sm:px-6 h-14 shrink-0">
      <div className="flex items-center gap-2 min-w-0 text-sm text-muted">
        <button
          type="button"
          onClick={onMenu}
          aria-label="Open menu"
          className="lg:hidden w-9 h-9 rounded-lg flex items-center justify-center text-plum hover:bg-lilac focus:outline-none focus-visible:ring-2 focus-visible:ring-violet-500"
        >
          <MenuIcon />
        </button>
        <span className="hidden sm:inline">Workspace</span>
        {section && <span className="hidden sm:inline" aria-hidden="true">/</span>}
        <span className="font-medium text-plum truncate">{section}</span>
      </div>
      <div className="flex items-center gap-3">
        <span className={`inline-flex items-center gap-1.5 text-xs font-medium ${cls}`} title="Live /health check">
          <span className={`w-2 h-2 rounded-full ${dot}`} aria-hidden="true" />
          {text}
        </span>
        <NotificationBell interventions={interventions} />
      </div>
    </header>
  );
}
