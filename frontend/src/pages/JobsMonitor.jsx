import { useState } from "react";
import PageHeader from "../components/PageHeader.jsx";
import Card from "../components/Card.jsx";
import DataTable from "../components/DataTable.jsx";
import Badge from "../components/Badge.jsx";
import Button from "../components/Button.jsx";
import { useTrackedJobs } from "../lib/useJobPolling.js";
import { cancelJob, CANCELABLE_STATUSES } from "../api/jobs.js";
import { updateTrackedJob } from "../lib/jobTracker.js";

function fmtTime(iso) {
  if (!iso) return "—";
  return new Date(iso).toLocaleString();
}

export default function JobsMonitor() {
  const jobs = useTrackedJobs();
  const [selected, setSelected] = useState(null);
  const [cancelling, setCancelling] = useState(null);

  async function handleCancel(jobId) {
    setCancelling(jobId);
    try {
      const fresh = await cancelJob(jobId);
      updateTrackedJob(jobId, fresh);
    } catch {
      // surfaced implicitly: next poll will show the job's real current status
    } finally {
      setCancelling(null);
    }
  }

  const selectedJob = jobs.find((j) => j.job_id === selected);

  return (
    <div>
      <PageHeader title="Jobs Monitor" breadcrumb="Workspace / Jobs Monitor" />

      <Card
        title="Extraction jobs"
        subtitle="Showing jobs started from this app (no server-side job history API exists yet)"
        className="mb-6"
      >
        <DataTable
          keyField="job_id"
          emptyMessage="No jobs yet. Start one from New Extraction."
          columns={[
            { key: "label", label: "Job" },
            { key: "platform", label: "Platform", render: (r) => <span className="capitalize">{r.platform}</span> },
            { key: "status", label: "Status", render: (r) => <Badge status={r.status} /> },
            {
              key: "progress",
              label: "Progress",
              render: (r) => (r.products_scraped != null ? `${r.products_scraped} products` : "—"),
            },
            { key: "created_at", label: "Started", render: (r) => fmtTime(r.created_at) },
            { key: "finished_at", label: "Finished", render: (r) => fmtTime(r.finished_at) },
            {
              key: "actions",
              label: "",
              render: (r) => (
                <div className="flex gap-2">
                  <Button variant="ghost" onClick={() => setSelected(r.job_id)}>
                    Details
                  </Button>
                  {CANCELABLE_STATUSES.has(r.status) && (
                    <Button
                      variant="danger"
                      disabled={cancelling === r.job_id}
                      onClick={() => handleCancel(r.job_id)}
                    >
                      {cancelling === r.job_id ? "Cancelling…" : "Cancel"}
                    </Button>
                  )}
                </div>
              ),
            },
          ]}
          rows={jobs}
        />
      </Card>

      {selectedJob && (
        <Card
          title={`Job detail — ${selectedJob.job_id}`}
          actions={
            <Button variant="ghost" onClick={() => setSelected(null)}>
              Close
            </Button>
          }
        >
          <div className="grid grid-cols-2 gap-4 text-sm">
            <div>
              <div className="text-plum/50">Status</div>
              <Badge status={selectedJob.status} />
            </div>
            <div>
              <div className="text-plum/50">Platform</div>
              <div className="capitalize font-medium">{selectedJob.platform}</div>
            </div>
            <div>
              <div className="text-plum/50">Products scraped</div>
              <div className="font-medium">{selectedJob.products_scraped ?? "—"}</div>
            </div>
            <div>
              <div className="text-plum/50">Records written</div>
              <div className="font-medium">{selectedJob.records_written ?? "—"}</div>
            </div>
            {selectedJob.error && (
              <div className="col-span-2">
                <div className="text-plum/50">Error</div>
                <div className="font-medium text-coral">{selectedJob.error}</div>
              </div>
            )}
            {selectedJob.exports && Object.keys(selectedJob.exports).length > 0 && (
              <div className="col-span-2">
                <div className="text-plum/50 mb-1">Exports</div>
                <ul className="list-disc list-inside">
                  {Object.entries(selectedJob.exports).map(([fmt, path]) => (
                    <li key={fmt} className="font-mono text-xs">
                      {fmt}: {path}
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        </Card>
      )}
    </div>
  );
}
