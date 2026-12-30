export function jobWarnings(job) {
  const warnings = job?.execution_meta?.warnings;
  return Array.isArray(warnings) ? warnings.filter(Boolean) : [];
}

/** Error, warnings and recovery info for a job status badge's tooltip. */
export function jobBadgeDetail(job) {
  const items = [];
  if (job?.error) items.push({ label: "error", text: job.error });
  items.push(...jobWarnings(job).map((w) => ({ label: "warning", text: w })));
  if (job?.recovery_count > 0) {
    items.push({
      label: "recovered",
      text: `auto-recovered ${job.recovery_count} time${job.recovery_count === 1 ? "" : "s"} after a stuck/stale worker`,
    });
  }
  return items.length ? items : undefined;
}
