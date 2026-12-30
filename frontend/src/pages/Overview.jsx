import { useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import PageHeader from "../components/PageHeader.jsx";
import Alert from "../components/Alert.jsx";
import BarChart from "../components/BarChart.jsx";
import Card from "../components/Card.jsx";
import DateTime from "../components/DateTime.jsx";
import StatCard from "../components/StatCard.jsx";
import DataTable from "../components/DataTable.jsx";
import Badge from "../components/Badge.jsx";
import Button from "../components/Button.jsx";
import LoadingSpinner from "../components/LoadingSpinner.jsx";
import PlatformTag from "../components/PlatformTag.jsx";
import { ActivityIcon, DatabaseIcon, ListCheckIcon, PlusCircleIcon, TargetIcon } from "../components/icons.jsx";
import { useTrackedJobs } from "../lib/useJobPolling.js";
import { TERMINAL_STATUSES } from "../api/jobs.js";
import { getRecordStats } from "../api/records.js";
import { formatISTWeekday } from "../lib/formatTime.js";
import { jobBadgeDetail } from "../lib/jobDetail.js";

const JOB_LIMIT = 100;
const TERMINAL_FAILURE_STATUSES = new Set([
  "failed", "access_restricted", "network_error", "cancelled",
]);

const RECENT_COLUMNS = [
  { key: "label", label: "Job", className: "max-w-[300px]" },
  { key: "platform", label: "Platform", render: (r) => <PlatformTag platform={r.platform} /> },
  { key: "status", label: "Status", render: (r) => <Badge status={r.status} title={jobBadgeDetail(r)} /> },
  { key: "records_written", label: "Records", align: "right" },
  { key: "created_at", label: "Created", render: (r) => <DateTime value={r.created_at} /> },
];

export default function Overview() {
  const navigate = useNavigate();
  const { jobs, loading, error } = useTrackedJobs(10000, JOB_LIMIT);
  const [stats, setStats] = useState(null);
  const [statsError, setStatsError] = useState(null);

  useEffect(() => {
    getRecordStats(7)
      .then(setStats)
      .catch((err) => setStatsError(err.message));
  }, []);

  const { active, completed, successRate } = useMemo(() => {
    const done = jobs.filter((j) => j.status === "completed").length;
    const failed = jobs.filter((j) => TERMINAL_FAILURE_STATUSES.has(j.status)).length;
    return {
      active: jobs.filter((j) => !TERMINAL_STATUSES.has(j.status)).length,
      completed: done,
      successRate: done + failed ? Math.round((done / (done + failed)) * 1000) / 10 : null,
    };
  }, [jobs]);

  const weekly = useMemo(
    () => (stats?.daily || []).map((d) => ({ key: d.date, label: formatISTWeekday(d.date), value: d.count })),
    [stats],
  );

  const scope = `Last ${JOB_LIMIT} jobs`;
  const shown = (v) => (loading ? "—" : v);

  return (
    <div>
      <PageHeader
        title="Overview"
        description="Collect, explore and understand data from multiple platforms."
        actions={
          <Button onClick={() => navigate("/new-extraction")}>
            <PlusCircleIcon aria-hidden="true" /> New extraction
          </Button>
        }
      />

      {error && <Alert tone="error" className="mb-4">Could not load jobs: {error}</Alert>}

      <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-4 mb-4">
        <StatCard icon={ActivityIcon} tone="sky" value={shown(active)} label="Active jobs" hint={scope} />
        <StatCard icon={ListCheckIcon} tone="emerald" value={shown(completed)} label="Completed jobs" hint={scope} />
        <StatCard
          icon={DatabaseIcon}
          value={stats ? stats.total_records.toLocaleString() : "—"}
          label="Records collected"
          hint="All time"
        />
        <StatCard
          icon={TargetIcon}
          tone="coral"
          value={shown(successRate == null ? "—" : `${successRate}%`)}
          label="Success rate"
          hint={scope}
        />
      </div>

      <div className="grid grid-cols-1 xl:grid-cols-5 gap-4 items-start">
        <Card title="Collection activity" subtitle="New records per day, last seven days" className="xl:col-span-2">
          {statsError && <Alert tone="error">Could not load collection activity: {statsError}</Alert>}
          {!stats && !statsError && <LoadingSpinner label="Loading collection activity…" />}
          {stats && <BarChart data={weekly} unit="records" caption="New records per day" />}
        </Card>

        <Card
          title="Recent jobs"
          subtitle="The five newest extraction jobs"
          className="xl:col-span-3 min-w-0"
          actions={<Button variant="ghost" size="sm" onClick={() => navigate("/jobs")}>View all jobs →</Button>}
        >
          <DataTable
            keyField="job_id"
            loading={loading}
            emptyMessage="No extraction jobs yet. Start one from New Extraction to see it here."
            columns={RECENT_COLUMNS}
            rows={jobs.slice(0, 5)}
          />
        </Card>
      </div>
    </div>
  );
}
