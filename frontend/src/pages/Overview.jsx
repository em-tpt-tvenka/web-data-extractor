import { useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import { BarChart, Bar, XAxis, Tooltip, ResponsiveContainer, Cell } from "recharts";
import PageHeader from "../components/PageHeader.jsx";
import Card from "../components/Card.jsx";
import StatCard from "../components/StatCard.jsx";
import DataTable from "../components/DataTable.jsx";
import Badge from "../components/Badge.jsx";
import Button from "../components/Button.jsx";
import LoadingSpinner from "../components/LoadingSpinner.jsx";
import { useTrackedJobs } from "../lib/useJobPolling.js";
import { TERMINAL_STATUSES } from "../api/jobs.js";
import { PlusCircleIcon } from "../components/icons.jsx";
import { getRecordStats } from "../api/records.js";
import { formatISTWeekday } from "../lib/formatTime.js";

const TERMINAL_FAILURE_STATUSES = new Set([
  "failed", "access_restricted", "network_error", "cancelled",
]);

export default function Overview() {
  const navigate = useNavigate();
  const { jobs } = useTrackedJobs();
  const [stats, setStats] = useState(null);
  const [statsError, setStatsError] = useState(null);

  useEffect(() => {
    getRecordStats(7)
      .then(setStats)
      .catch((err) => setStatsError(err.message));
  }, []);

  const { activeCount, completedCount } = useMemo(() => {
    const active = jobs.filter((j) => !TERMINAL_STATUSES.has(j.status)).length;
    const completed = jobs.filter((j) => j.status === "completed").length;
    return { activeCount: active, completedCount: completed };
  }, [jobs]);

  const successRate = useMemo(() => {
    const finished = jobs.filter(
      (j) => j.status === "completed" || TERMINAL_FAILURE_STATUSES.has(j.status)
    );
    if (!finished.length) return null;
    const ok = finished.filter((j) => j.status === "completed").length;
    return Math.round((ok / finished.length) * 1000) / 10;
  }, [jobs]);

  const weeklyActivity = useMemo(() => {
    if (!stats) return [];
    const max = Math.max(...stats.daily.map((d) => d.count), 0);
    return stats.daily.map((d) => ({
      day: formatISTWeekday(d.date),
      records: d.count,
      peak: max > 0 && d.count === max,
    }));
  }, [stats]);

  const recentJobs = jobs.slice(0, 5);

  return (
    <div>
      <PageHeader title="Overview" breadcrumb="Workspace / Overview" />

      <Card className="mb-4 bg-gradient-to-br from-lavender/50 to-ivory">
        <span className="text-[11px] font-semibold tracking-wide uppercase px-2.5 py-1 rounded-full bg-violet/15 text-plum">
          Intelligence overview
        </span>
        <h2 className="text-2xl font-bold text-plum mt-2.5 mb-1.5">Your data, beautifully connected.</h2>
        <p className="text-sm text-plum/60 mb-4">Collect, explore and understand data from multiple platforms.</p>
        <Button onClick={() => navigate("/new-extraction")}>
          <PlusCircleIcon /> New extraction
        </Button>
      </Card>

      <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-4">
        <StatCard value={activeCount} label="Active jobs (this session)" dot="violet" />
        <StatCard value={completedCount} label="Completed jobs (this session)" dot="emerald" />
        <StatCard
          value={stats ? stats.total_records.toLocaleString() : "—"}
          label="Records collected (all time)"
          dot="coral"
        />
        <StatCard
          value={successRate == null ? "—" : `${successRate}%`}
          label="Success rate (this session)"
          dot="plum"
        />
      </div>

      <Card
        title="Collection activity"
        subtitle="Records collected over the last seven days"
        className="mb-4"
      >
        {statsError && <p className="text-sm text-coral">Could not load collection activity: {statsError}</p>}
        {!stats && !statsError && <LoadingSpinner label="Loading collection activity…" />}
        {stats && (
          <>
            <ResponsiveContainer width="100%" height={220}>
              <BarChart data={weeklyActivity} barCategoryGap="28%">
                <XAxis
                  dataKey="day"
                  axisLine={false}
                  tickLine={false}
                  tick={{ fill: "#51445E", fontSize: 12 }}
                />
                <Tooltip
                  cursor={{ fill: "#E9E2F0", opacity: 0.4 }}
                  contentStyle={{ borderRadius: 12, border: "1px solid #E9E2F0", fontSize: 13 }}
                  formatter={(value) => [`${value.toLocaleString()} records`, "Collected"]}
                />
                <Bar dataKey="records" radius={[4, 4, 0, 0]} maxBarSize={48}>
                  {weeklyActivity.map((entry, i) => (
                    <Cell key={i} fill={entry.peak ? "#D9957E" : "#B99ACB"} />
                  ))}
                </Bar>
              </BarChart>
            </ResponsiveContainer>
            <p className="text-xs text-plum/50 mt-2">
              <span className="inline-block w-2 h-2 rounded-full bg-violet mr-1" /> Daily volume
              <span className="inline-block w-2 h-2 rounded-full bg-coral ml-3 mr-1" /> Highest day
            </p>
          </>
        )}
      </Card>

      <Card title="Recent jobs" subtitle="Jobs started from this app">
        <DataTable
          keyField="job_id"
          emptyMessage="No extraction jobs yet. Start one from New Extraction to see it here."
          columns={[
            { key: "label", label: "Job" },
            { key: "platform", label: "Platform" },
            {
              key: "status",
              label: "Status",
              render: (r) => {
                const items = [];
                if (r.error) items.push({ label: "error", text: r.error });
                items.push(
                  ...(r.execution_meta?.warnings?.filter(Boolean) || []).map((w) => ({
                    label: "warning",
                    text: w,
                  }))
                );
                if (r.recovery_count > 0) {
                  items.push({
                    label: "recovered",
                    text: `auto-recovered ${r.recovery_count} time${r.recovery_count === 1 ? "" : "s"} after a stuck/stale worker`,
                  });
                }
                return <Badge status={r.status} title={items.length ? items : undefined} />;
              },
            },
          ]}
          rows={recentJobs}
        />
        <div className="mt-2 text-right">
          <Button variant="ghost" onClick={() => navigate("/jobs")}>
            View jobs →
          </Button>
        </div>
      </Card>

      <p className="text-center text-xs text-plum/40 mt-6 tracking-wide">
        DATAVANTIS AI
      </p>
    </div>
  );
}
