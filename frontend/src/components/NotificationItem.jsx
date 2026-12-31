import Badge from "./Badge.jsx";
import LiveText from "./LiveText.jsx";
import { formatDuration, formatIST } from "../lib/formatTime.js";

/** One notification, in the header bell and on the Notifications page. */
export default function NotificationItem({ notification: n, onOpen }) {
  return (
    <button
      type="button"
      onClick={() => onOpen(n)}
      className="w-full text-left flex items-start gap-2.5 px-4 py-3 hover:bg-violet-50 focus:outline-none focus-visible:bg-violet-50"
    >
      <span className={`mt-1.5 w-2 h-2 rounded-full shrink-0 ${n.read ? "" : "bg-coral-600"}`} aria-hidden="true" />
      <span className="flex-1 min-w-0">
        {!n.read && <span className="sr-only">Unread. </span>}
        <span className={`block text-sm text-plum ${n.read ? "" : "font-semibold"}`}>{n.title}</span>
        {n.detail && <span className="text-xs text-muted mt-0.5 line-clamp-2 break-words">{n.detail}</span>}
        <span className="block text-xs text-muted mt-0.5 tabular-nums">
          {n.actionNeeded
            ? <>Job paused, waiting for you for <LiveText render={() => formatDuration(n.at)} /></>
            : formatIST(n.at)}
        </span>
      </span>
      <span className="shrink-0"><Badge status={n.status} /></span>
    </button>
  );
}
