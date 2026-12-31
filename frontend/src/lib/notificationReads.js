import { timeOf } from "./notifications.js";

// Which notifications were read, kept in this browser only: everything up to
// `readUpTo` (ms), plus single `ids` read after that.
const KEY = "datapulse.notification_reads";

function save(reads) {
  try {
    localStorage.setItem(KEY, JSON.stringify(reads));
  } catch {
    // storage unavailable: read state lasts until the page is reloaded
  }
  return reads;
}

/** On first use, everything that already happened counts as read. */
export function loadReads() {
  try {
    const saved = JSON.parse(localStorage.getItem(KEY));
    if (Number.isFinite(saved?.readUpTo) && Array.isArray(saved.ids)) return saved;
  } catch {
    // unreadable: start again
  }
  return save({ readUpTo: Date.now(), ids: [] });
}

/** A job waiting for a person is read only once it was opened or marked, never
 * because of its age: it still needs someone. */
export function isRead(notification, reads) {
  if (reads.ids.includes(notification.id)) return true;
  if (notification.actionNeeded) return false;
  return !!notification.acknowledged || timeOf(notification) <= reads.readUpTo;
}

export function withRead(reads, id) {
  return reads.ids.includes(id) ? reads : save({ ...reads, ids: [...reads.ids, id].slice(-500) });
}

/** Reads up to the newest listed one, not up to now: something that finished
 * since the last poll has not been seen yet. */
export function withAllRead(reads, notifications) {
  const times = notifications.filter((n) => !n.actionNeeded).map(timeOf);
  const ids = notifications.filter((n) => n.actionNeeded).map((n) => n.id);
  return save({ readUpTo: Math.max(reads.readUpTo, ...times), ids });
}
