import { useState } from "react";
import PageHeader from "../components/PageHeader.jsx";
import Card from "../components/Card.jsx";
import DataTable from "../components/DataTable.jsx";
import Badge from "../components/Badge.jsx";
import Button from "../components/Button.jsx";
import { useTrackedJobs } from "../lib/useJobPolling.js";
import { cancelJob, CANCELABLE_STATUSES } from "../api/jobs.js";
import { formatIST } from "../lib/formatTime.js";

const fmtTime = formatIST;

function jobWarnings(job) {
  const warnings = job?.execution_meta?.warnings;
  return Array.isArray(warnings) ? warnings.filter(Boolean) : [];
}

function jobBadgeDetail(job) {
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

export default function JobsMonitor() {
  const { jobs, refresh } = useTrackedJobs();
  const [selected, setSelected] = useState(null);
  const [cancelling, setCancelling] = useState(null);

  async function handleCancel(jobId) {
    setCancelling(jobId);
    try {
      await cancelJob(jobId);
      await refresh();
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
        subtitle="Full job history, most recently started first"
        className="mb-4"
      >
        <DataTable
          keyField="job_id"
          emptyMessage="No jobs yet. Start one from New Extraction."
          columns={[
            { key: "label", label: "Job" },
            { key: "platform", label: "Platform", render: (r) => <span className="capitalize">{r.platform}</span> },
            {
              key: "status",
              label: "Status",
              render: (r) => <Badge status={r.status} title={jobBadgeDetail(r)} />,
            },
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
          <div className="grid grid-cols-2 gap-3 text-sm">
            <div>
              <div className="text-plum/50">Status</div>
              <Badge status={selectedJob.status} title={jobBadgeDetail(selectedJob)} />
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
            {jobWarnings(selectedJob).length > 0 && (
              <div className="col-span-2">
                <div className="text-plum/50 mb-1">Warnings</div>
                <ul className="list-disc list-inside space-y-0.5">
                  {jobWarnings(selectedJob).map((w, i) => (
                    <li key={i} className="text-amber-700">{w}</li>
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
