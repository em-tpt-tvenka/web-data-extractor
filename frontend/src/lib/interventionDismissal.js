// Tracks which challenge_ids the popup has already been shown+dismissed for.
// This is purely a client-side "don't show the toast again" marker -- it
// never calls /fail or /cancel, so a dismissed request stays fully live and
// actionable from CAPTCHA & Access.
const KEY = "datapulse.dismissed_interventions";

function readAll() {
  try {
    const raw = localStorage.getItem(KEY);
    return raw ? new Set(JSON.parse(raw)) : new Set();
  } catch {
    return new Set();
  }
}

function writeAll(ids) {
  localStorage.setItem(KEY, JSON.stringify([...ids].slice(-500)));
}

export function isDismissed(challengeId) {
  return readAll().has(challengeId);
}

export function dismiss(challengeId) {
  const ids = readAll();
  ids.add(challengeId);
  writeAll(ids);
}
