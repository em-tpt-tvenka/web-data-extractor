import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import Button from "./Button.jsx";
import LiveText from "./LiveText.jsx";
import { BellIcon } from "./icons.jsx";
import { formatDuration } from "../lib/formatTime.js";
import { interventionTypeLabel } from "../lib/interventionLabels.js";
import { platformLabel } from "../lib/labels.js";

/** Header bell: opens a list of the jobs waiting for a person. Choosing one
 * goes to CAPTCHA & Access, where it can be resolved. */
export default function NotificationBell({ interventions }) {
  const [open, setOpen] = useState(false);
  const rootRef = useRef(null);
  const buttonRef = useRef(null);
  const navigate = useNavigate();
  const count = interventions.length;

  // Click outside or Esc closes the list.
  useEffect(() => {
    if (!open) return undefined;
    const onDown = (e) => !rootRef.current?.contains(e.target) && setOpen(false);
    const onKey = (e) => {
      if (e.key !== "Escape") return;
      setOpen(false);
      buttonRef.current?.focus();
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  function openCaptchaPage() {
    setOpen(false);
    navigate("/captcha");
  }

  return (
    <div ref={rootRef} className="relative">
      <button
        ref={buttonRef}
        type="button"
        aria-expanded={open}
        aria-label={count ? `Notifications, ${count} waiting` : "Notifications"}
        onClick={() => setOpen((v) => !v)}
        className={`relative w-9 h-9 rounded-lg flex items-center justify-center hover:bg-lilac hover:text-plum focus:outline-none focus-visible:ring-2 focus-visible:ring-violet-500 ${
          open ? "bg-lilac text-plum" : "text-muted"
        }`}
      >
        <BellIcon />
        {count > 0 && (
          <span className="absolute top-0 right-0 min-w-[18px] h-[18px] px-1 rounded-full bg-coral-600 text-white text-[10px] font-bold flex items-center justify-center">
            {count > 9 ? "9+" : count}
          </span>
        )}
      </button>

      {open && (
        <div
          role="region"
          aria-label="Notifications"
          className="absolute right-0 top-11 z-[910] w-80 max-w-[calc(100vw-2rem)] rounded-xl bg-white border border-violet/30 shadow-xl shadow-plum/20"
        >
          <p className="px-4 py-3 text-sm font-semibold text-plum border-b border-violet/15">Notifications</p>
          {count === 0 ? (
            <p className="px-4 py-8 text-sm text-muted text-center">No new notifications.</p>
          ) : (
            <>
              <ul className="max-h-80 overflow-y-auto divide-y divide-violet/10">
                {interventions.map((c) => (
                  <li key={c.challenge_id}>
                    <button
                      type="button"
                      onClick={openCaptchaPage}
                      className="w-full text-left px-4 py-3 hover:bg-violet-50 focus:outline-none focus-visible:bg-violet-50"
                    >
                      <span className="block text-sm font-medium text-plum">
                        {platformLabel(c.platform)}: {interventionTypeLabel(c.challenge_type)}
                      </span>
                      <span className="block text-xs text-muted mt-0.5 tabular-nums">
                        Job paused, waiting for you for <LiveText render={() => formatDuration(c.detected_at)} />
                      </span>
                    </button>
                  </li>
                ))}
              </ul>
              <div className="px-4 py-3 border-t border-violet/15">
                <Button size="sm" className="w-full" onClick={openCaptchaPage}>Open CAPTCHA & Access</Button>
              </div>
            </>
          )}
        </div>
      )}
    </div>
  );
}
