import { useEffect, useState } from "react";
import PageHeader from "../components/PageHeader.jsx";
import Card from "../components/Card.jsx";
import DataTable from "../components/DataTable.jsx";
import DemoBadge from "../components/DemoBadge.jsx";
import { useTrackedJobs } from "../lib/useJobPolling.js";

export default function SystemOperations() {
  const [health, setHealth] = useState("checking");
  const jobs = useTrackedJobs();

  useEffect(() => {
    fetch("/health")
      .then((r) => r.json())
      .then((d) => setHealth(d.status === "ok" ? "online" : "error"))
      .catch(() => setHealth("error"));
  }, []);

  const services = [
    { name: "API service", status: health, demo: false },
    { name: "MongoDB", status: "unknown", demo: true },
    { name: "Redis / queue", status: "unknown", demo: true },
    { name: "Worker", status: "unknown", demo: true },
    { name: "Report service", status: "unknown", demo: true },
  ];

  const recentErrors = jobs.filter((j) => j.error).slice(0, 10);

  return (
    <div>
      <PageHeader title="System Operations" breadcrumb="Workspace / System Operations" />

      <Card
        title="Service status"
        subtitle="Only the API's /health check is live today; the rest need a monitoring endpoint this backend doesn't expose yet"
        className="mb-6"
      >
        <div className="grid grid-cols-2 md:grid-cols-5 gap-4">
          {services.map((s) => (
            <div key={s.name} className="rounded-xl border border-violet/15 bg-lilac/30 p-4">
              <div className="flex items-center justify-between mb-2">
                <span
                  className={`w-2.5 h-2.5 rounded-full ${
                    s.status === "online"
                      ? "bg-emerald-500"
                      : s.status === "error"
                      ? "bg-red-500"
                      : "bg-plum/20"
                  }`}
                />
                {s.demo && <DemoBadge />}
              </div>
              <p className="text-sm font-semibold text-plum">{s.name}</p>
              <p className="text-xs text-plum/50 capitalize">{s.status}</p>
            </div>
          ))}
        </div>
      </Card>

      <Card title="Recent job errors" subtitle="Real errors from jobs started in this app">
        <DataTable
          keyField="job_id"
          emptyMessage="No job errors recorded in this session."
          columns={[
            { key: "label", label: "Job" },
            { key: "platform", label: "Platform", render: (r) => <span className="capitalize">{r.platform}</span> },
            { key: "error", label: "Error" },
          ]}
          rows={recentErrors}
        />
      </Card>
    </div>
  );
}
