import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import Button from "./Button.jsx";
import NotificationItem from "./NotificationItem.jsx";
import { BellIcon } from "./icons.jsx";

// The list shows this many unread notifications; the Notifications page has
// all of them, read ones included.
const LIMIT = 10;

/** Header bell: opens a list of the unread notifications. Choosing one marks
 * it read, which removes it from this list, and goes to the page it is about.
 * `feed`: what App.jsx's useNotifications returns. */
export default function NotificationBell({ feed }) {
  const [open, setOpen] = useState(false);
  const rootRef = useRef(null);
  const buttonRef = useRef(null);
  const navigate = useNavigate();
  const { notifications, unreadCount: count, loading, failedSources, markRead } = feed;
  const unread = notifications.filter((n) => !n.read);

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

  function goTo(path) {
    setOpen(false);
    navigate(path);
  }

  function openNotification(notification) {
    markRead(notification.id);
    goTo(notification.to);
  }

  return (
    <div ref={rootRef} className="relative">
      <button
        ref={buttonRef}
        type="button"
        aria-expanded={open}
        aria-label={count ? `Notifications, ${count} unread` : "Notifications"}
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
          className="absolute right-0 top-11 z-[910] w-96 max-w-[calc(100vw-2rem)] rounded-xl bg-white border border-violet/30 shadow-xl shadow-plum/20"
        >
          <p className="px-4 py-3 text-sm font-semibold text-plum border-b border-violet/15">Notifications</p>
          {count === 0 ? (
            <p className="px-4 py-8 text-sm text-muted text-center">
              {loading ? "Loading…" : failedSources.length ? "Could not load notifications." : "No unread notifications."}
            </p>
          ) : (
            <ul className="max-h-[min(28rem,60vh)] overflow-y-auto divide-y divide-violet/10">
              {unread.slice(0, LIMIT).map((n) => (
                <li key={n.id}><NotificationItem notification={n} onOpen={openNotification} /></li>
              ))}
            </ul>
          )}
          {notifications.length > 0 && (
            <div className="px-4 py-3 border-t border-violet/15">
              {/* Below the limit this is the way to the read ones. */}
              <Button
                size="sm" className="w-full" variant={count >= LIMIT ? "primary" : "ghost"}
                onClick={() => goTo("/notifications")}
              >
                {count >= LIMIT ? "Read more" : "View all notifications"}
              </Button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
