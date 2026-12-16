// No list-all-jobs endpoint exists on the backend (confirmed by survey), so
// "my jobs" is tracked client-side: every job created from this app is saved
// here, and Jobs Monitor/Overview poll each tracked id's real status from
// GET /jobs/{id}. This only ever shows jobs started from this browser --
// never presented as a full server-side job history.
const KEY = "datapulse.jobs";

function readAll() {
  try {
    const raw = localStorage.getItem(KEY);
    return raw ? JSON.parse(raw) : [];
  } catch {
    return [];
  }
}

function writeAll(jobs) {
  localStorage.setItem(KEY, JSON.stringify(jobs));
}

export function trackJob({ job_id, platform, status, created_at, label }) {
  const jobs = readAll();
  jobs.unshift({ job_id, platform, status, created_at, label: label || platform });
  writeAll(jobs.slice(0, 100));
}

export function listTrackedJobs() {
  return readAll();
}

export function updateTrackedJob(jobId, patch) {
  const jobs = readAll().map((j) => (j.job_id === jobId ? { ...j, ...patch } : j));
  writeAll(jobs);
}

export function removeTrackedJob(jobId) {
  writeAll(readAll().filter((j) => j.job_id !== jobId));
}
