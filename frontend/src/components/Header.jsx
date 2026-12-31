import { useState } from "react";
import { usePolling } from "../lib/usePolling.js";
import NotificationBell from "./NotificationBell.jsx";
import { MenuIcon } from "./icons.jsx";

const HEALTH = {
  checking: { text: "Checking…", dot: "bg-muted", cls: "text-muted" },
  online: { text: "API online", dot: "bg-emerald-500", cls: "text-emerald-700" },
  down: { text: "API down", dot: "bg-red-500", cls: "text-red-700" },
};

/** `titleRef`: receives the element each page puts its title in (PageLayout). */
export default function Header({ feed, onMenu, titleRef }) {
  const [health, setHealth] = useState("checking");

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
    <header className="flex items-center justify-between gap-3 bg-white border-b border-violet/20 px-4 sm:px-6 h-16 shrink-0">
      <div className="flex items-center gap-2 min-w-0 flex-1">
        <button
          type="button"
          onClick={onMenu}
          aria-label="Open menu"
          className="lg:hidden shrink-0 w-9 h-9 rounded-lg flex items-center justify-center text-plum hover:bg-lilac focus:outline-none focus-visible:ring-2 focus-visible:ring-violet-500"
        >
          <MenuIcon />
        </button>
        <div ref={titleRef} className="flex items-center gap-3 min-w-0 flex-1" />
      </div>
      <div className="flex items-center gap-3 shrink-0">
        <span className={`relative inline-flex items-center gap-1.5 text-xs font-medium ${cls}`} title="Live /health check">
          <span className={`w-2 h-2 rounded-full ${dot}`} aria-hidden="true" />
          <span className="sr-only sm:not-sr-only whitespace-nowrap">{text}</span>
        </span>
        <NotificationBell feed={feed} />
      </div>
    </header>
  );
}
