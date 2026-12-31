import { useCallback, useMemo, useState } from "react";
import { listAnomalies } from "../api/captcha.js";
import { listGuidanceDocuments } from "../api/guidance.js";
import { listJobs } from "../api/jobs.js";
import { listReports } from "../api/reports.js";
import { isRead, loadReads, withAllRead, withRead } from "./notificationReads.js";
import { buildNotifications } from "./notifications.js";
import { usePolledState, usePolling } from "./usePolling.js";

const SOURCES = [
  { key: "anomalies", label: "anomalies", load: () => listAnomalies() },
  { key: "jobs", label: "jobs", load: () => listJobs(100) },
  { key: "reports", label: "reports", load: async () => (await listReports()).reports || [] },
  { key: "guidance", label: "guidance documents", load: () => listGuidanceDocuments() },
];

/** Everything the bell and the Notifications page show. Mounted once in
 * App.jsx, which already polls `interventions`. A source that cannot be
 * loaded keeps its last known items and is named in `failedSources`. */
export function useNotifications(interventions, intervalMs = 30000) {
  const [data, setData] = useState({});
  const [failedSources, setFailedSources] = usePolledState([]);
  const [loading, setLoading] = useState(true);
  const [reads, setReads] = useState(loadReads);

  usePolling(async () => {
    const results = await Promise.allSettled(SOURCES.map((s) => s.load()));
    const loaded = {};
    results.forEach((r, i) => {
      if (r.status === "fulfilled") loaded[SOURCES[i].key] = r.value;
    });
    setData((prev) => {
      const next = { ...prev, ...loaded };
      return JSON.stringify(prev) === JSON.stringify(next) ? prev : next;
    });
    setFailedSources(SOURCES.filter((_, i) => results[i].status === "rejected").map((s) => s.label));
    setLoading(false);
  }, intervalMs);

  const notifications = useMemo(
    () => buildNotifications({ ...data, interventions }).map((n) => ({ ...n, read: isRead(n, reads) })),
    [data, interventions, reads],
  );
  const markRead = useCallback((id) => setReads((prev) => withRead(prev, id)), []);
  const markAllRead = useCallback(() => setReads((prev) => withAllRead(prev, notifications)), [notifications]);

  return {
    notifications,
    unreadCount: notifications.filter((n) => !n.read).length,
    loading,
    failedSources,
    markRead,
    markAllRead,
  };
}
