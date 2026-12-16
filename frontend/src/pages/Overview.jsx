import { useMemo } from "react";
import { useNavigate } from "react-router-dom";
import { BarChart, Bar, XAxis, Tooltip, ResponsiveContainer, Cell } from "recharts";
import PageHeader from "../components/PageHeader.jsx";
import Card from "../components/Card.jsx";
import StatCard from "../components/StatCard.jsx";
import DataTable from "../components/DataTable.jsx";
import Badge from "../components/Badge.jsx";
import Button from "../components/Button.jsx";
import DemoBadge from "../components/DemoBadge.jsx";
import { useTrackedJobs } from "../lib/useJobPolling.js";
import { TERMINAL_STATUSES } from "../api/jobs.js";
import { PlusCircleIcon } from "../components/icons.jsx";

// Illustrative only -- no aggregate collection-activity API exists yet.
// Marked with DemoBadge + the footer disclaimer, never presented as live.
const DEMO_ACTIVITY = [
  { day: "Mon", records: 1800 },
  { day: "Tue", records: 2600 },
  { day: "Wed", records: 2100 },
  { day: "Thu", records: 3000 },
  { day: "Fri", records: 2300 },
  { day: "Sat", records: 3400, peak: true },
  { day: "Sun", records: 2800 },
];

export default function Overview() {
  const navigate = useNavigate();
  const jobs = useTrackedJobs();

  const { activeCount, completedCount } = useMemo(() => {
    const active = jobs.filter((j) => !TERMINAL_STATUSES.has(j.status)).length;
    const completed = jobs.filter((j) => j.status === "completed").length;
    return { activeCount: active, completedCount: completed };
  }, [jobs]);

  const recentJobs = jobs.slice(0, 5);

  return (
    <div>
      <PageHeader title="Overview" breadcrumb="Workspace / Overview" />

      <Card className="mb-6 bg-gradient-to-br from-lavender/50 to-ivory">
        <DemoBadge label="Intelligence overview" />
        <h2 className="text-3xl font-bold text-plum mt-3 mb-2">Your data, beautifully connected.</h2>
        <p className="text-plum/60 mb-5">Collect, explore and understand data from multiple platforms.</p>
        <Button onClick={() => navigate("/new-extraction")}>
          <PlusCircleIcon /> New extraction
        </Button>
      </Card>

      <div className="grid grid-cols-2 md:grid-cols-4 gap-4 mb-6">
        <StatCard value={activeCount} label="Active jobs (this session)" dot="violet" />
        <StatCard value={completedCount} label="Completed jobs (this session)" dot="emerald" />
        <StatCard value="24,891" label="Products collected" dot="coral" demo />
        <StatCard value="96.8%" label="Success rate" dot="plum" demo />
      </div>

      <Card
        title="Collection activity"
        subtitle="Records collected over the last seven days"
        actions={<DemoBadge />}
        className="mb-6"
      >
        <ResponsiveContainer width="100%" height={220}>
          <BarChart data={DEMO_ACTIVITY} barCategoryGap="28%">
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
              {DEMO_ACTIVITY.map((entry, i) => (
                <Cell key={i} fill={entry.peak ? "#D9957E" : "#B99ACB"} />
              ))}
            </Bar>
          </BarChart>
        </ResponsiveContainer>
        <p className="text-xs text-plum/50 mt-2">
          <span className="inline-block w-2 h-2 rounded-full bg-violet mr-1" /> Daily volume
          <span className="inline-block w-2 h-2 rounded-full bg-coral ml-3 mr-1" /> Highest day
        </p>
      </Card>

      <Card title="Recent jobs" subtitle="Jobs started from this app">
        <DataTable
          keyField="job_id"
          emptyMessage="No extraction jobs yet. Start one from New Extraction to see it here."
          columns={[
            { key: "label", label: "Job" },
            { key: "platform", label: "Platform" },
            { key: "status", label: "Status", render: (r) => <Badge status={r.status} /> },
          ]}
          rows={recentJobs}
        />
        <div className="mt-2 text-right">
          <Button variant="ghost" onClick={() => navigate("/jobs")}>
            View jobs →
          </Button>
        </div>
      </Card>

      <p className="text-center text-xs text-plum/40 mt-8 tracking-wide">
        DATAVANTIS AI · Some metrics are illustrative
      </p>
    </div>
  );
}
