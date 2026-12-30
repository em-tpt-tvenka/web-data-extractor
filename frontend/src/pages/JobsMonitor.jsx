import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import PageHeader from "../components/PageHeader.jsx";
import Card from "../components/Card.jsx";
import DataTable from "../components/DataTable.jsx";
import Badge from "../components/Badge.jsx";
import Button from "../components/Button.jsx";
import Alert from "../components/Alert.jsx";
import DateTime from "../components/DateTime.jsx";
import EmptyState from "../components/EmptyState.jsx";
import LiveText from "../components/LiveText.jsx";
import PlatformTag from "../components/PlatformTag.jsx";
import Pagination from "../components/Pagination.jsx";
import JobDetailsDrawer from "../components/JobDetailsDrawer.jsx";
import { SearchInput, Select } from "../components/inputs.jsx";
import { useTrackedJobs } from "../lib/useJobPolling.js";
import { cancelJob, CANCELABLE_STATUSES, STATUS_GROUPS } from "../api/jobs.js";
import { formatDuration } from "../lib/formatTime.js";
import { jobBadgeDetail } from "../lib/jobDetail.js";
import { platformLabel } from "../lib/labels.js";

const POLL_MS = 4000;
const HISTORY_LIMIT = 500; // the API's maximum

function inGroup(job, group) {
  return !group.statuses || group.statuses.includes(job.status);
}

export default function JobsMonitor() {
  const { jobs, loading, error, refresh } = useTrackedJobs(POLL_MS, HISTORY_LIMIT);
  const [group, setGroup] = useState("all");
  const [platform, setPlatform] = useState("all");
  const [query, setQuery] = useState("");
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(10);
  const [selectedId, setSelectedId] = useState(null);
  const [cancelling, setCancelling] = useState(null);
  const [refreshing, setRefreshing] = useState(false);
  const searchRef = useRef(null);

  async function handleCancel(jobId) {
    setCancelling(jobId);
    try {
      await cancelJob(jobId);
      await refresh();
    } catch {
      // the next poll shows the job's real current status
    } finally {
      setCancelling(null);
    }
  }

  async function handleRefresh() {
    setRefreshing(true);
    await refresh();
    setRefreshing(false);
  }

  // "/" focuses the search box (unless already typing somewhere).
  useEffect(() => {
    const onKey = (e) => {
      const tag = document.activeElement?.tagName;
      if (e.key === "/" && tag !== "INPUT" && tag !== "TEXTAREA" && tag !== "SELECT") {
        e.preventDefault();
        searchRef.current?.focus();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const platforms = useMemo(
    () => [...new Set(jobs.map((j) => j.platform).filter(Boolean))].sort(),
    [jobs],
  );

  // Platform + search narrow the list first, so each status option's count
  // reflects what choosing it will actually show.
  const searched = useMemo(() => {
    const q = query.trim().toLowerCase();
    return jobs.filter((j) => {
      if (platform !== "all" && j.platform !== platform) return false;
      if (!q) return true;
      return [j.label, j.platform, platformLabel(j.platform)].some((v) => (v || "").toLowerCase().includes(q));
    });
  }, [jobs, platform, query]);

  const counts = useMemo(
    () => Object.fromEntries(STATUS_GROUPS.map((g) => [g.key, searched.filter((j) => inGroup(j, g)).length])),
    [searched],
  );

  const activeGroup = STATUS_GROUPS.find((g) => g.key === group) || STATUS_GROUPS[0];
  const filtered = useMemo(() => searched.filter((j) => inGroup(j, activeGroup)), [searched, activeGroup]);

  const pageCount = Math.max(1, Math.ceil(filtered.length / pageSize));
  useEffect(() => { setPage(1); }, [group, platform, query, pageSize]);
  useEffect(() => { if (page > pageCount) setPage(pageCount); }, [page, pageCount]);
  const pageRows = filtered.slice((page - 1) * pageSize, page * pageSize);

  const filtersOn = group !== "all" || platform !== "all" || query.trim() !== "";
  const clearFilters = () => { setGroup("all"); setPlatform("all"); setQuery(""); };
  const selectedJob = jobs.find((j) => j.job_id === selectedId) || null;
  const closeDrawer = useCallback(() => setSelectedId(null), []);
  const activeCount = jobs.filter((j) => CANCELABLE_STATUSES.has(j.status)).length;

  const columns = [
    {
      key: "label",
      label: "Job",
      className: "max-w-[260px]",
      render: (r) => (
        <button
          type="button"
          onClick={() => setSelectedId(r.job_id)}
          className="text-left max-w-full py-1 group focus:outline-none"
          title={r.label}
        >
          <div className="font-semibold text-plum truncate group-hover:text-violet-600 group-focus-visible:underline">
            {r.label || r.platform}
          </div>
        </button>
      ),
    },
    {
      key: "platform",
      label: "Platform",
      render: (r) => <PlatformTag platform={r.platform} />,
    },
    { key: "status", label: "Status", render: (r) => <Badge status={r.status} title={jobBadgeDetail(r)} /> },
    {
      key: "progress",
      label: "Progress",
      render: (r) => (
        <div>
          <div className="font-medium text-plum">{r.products_scraped ?? 0} products</div>
          <div className="text-xs text-muted">{r.records_written ?? 0} records</div>
        </div>
      ),
    },
    {
      key: "started",
      label: "Started",
      render: (r) => <DateTime value={r.started_at || r.created_at} />,
    },
    {
      key: "duration",
      label: "Duration",
      render: (r) => {
        const live = CANCELABLE_STATUSES.has(r.status);
        return (
          <span className={`tabular-nums ${live ? "text-sky-700 font-medium" : "text-plum"}`}>
            <LiveText
              live={live}
              render={() => formatDuration(r.started_at || r.created_at, live ? null : r.finished_at)}
            />
          </span>
        );
      },
    },
    {
      key: "actions",
      label: "",
      render: (r) => (
        <div className="flex gap-2 justify-end">
          <Button variant="secondary" size="sm" onClick={() => setSelectedId(r.job_id)}>
            Details
          </Button>
          {CANCELABLE_STATUSES.has(r.status) && (
            <Button
              variant="danger"
              size="sm"
              disabled={cancelling === r.job_id}
              onClick={() => handleCancel(r.job_id)}
            >
              {cancelling === r.job_id ? "Cancelling…" : "Cancel"}
            </Button>
          )}
        </div>
      ),
    },
  ];

  return (
    <div>
      <PageHeader title="Jobs Monitor" description="Follow, inspect and cancel extraction jobs." />

      {error && <Alert tone="error" className="mb-4">Could not refresh jobs, showing the last known list: {error}</Alert>}

      <Card
        title="Extraction jobs"
        subtitle={`${jobs.length} job${jobs.length === 1 ? "" : "s"} · ${activeCount} active · updates every ${POLL_MS / 1000}s`}
        className="mb-4"
        actions={
          <Button variant="secondary" size="sm" onClick={handleRefresh} disabled={refreshing}>
            <span className={refreshing ? "inline-block animate-spin" : "inline-block"} aria-hidden="true">↻</span>
            {refreshing ? "Refreshing…" : "Refresh"}
          </Button>
        }
      >
        {/* Search + status + platform */}
        <div className="flex flex-wrap items-center gap-2 mb-4">
          <SearchInput
            ref={searchRef}
            value={query}
            onChange={setQuery}
            label="Search jobs"
            placeholder="Search by job name or platform name, e.g. smart phones or Instagram"
            shortcut="/"
            className="flex-1 min-w-[240px]"
          />
          <Select
            value={group}
            onChange={(e) => setGroup(e.target.value)}
            aria-label="Filter by status"
            className="w-auto"
          >
            {STATUS_GROUPS.map((g) => (
              <option key={g.key} value={g.key}>
                {g.key === "all" ? "All statuses" : g.label} ({counts[g.key] ?? 0})
              </option>
            ))}
          </Select>
          <Select
            value={platform}
            onChange={(e) => setPlatform(e.target.value)}
            aria-label="Filter by platform"
            className="w-auto"
          >
            <option value="all">All platforms</option>
            {platforms.map((p) => (
              <option key={p} value={p}>{platformLabel(p)}</option>
            ))}
          </Select>
          {filtersOn && (
            <Button variant="ghost" size="sm" onClick={clearFilters}>
              Clear filters
            </Button>
          )}
        </div>

        {loading ? (
          <DataTable loading columns={columns} />
        ) : jobs.length === 0 ? (
          <EmptyState message="No jobs yet. Start one from New Extraction." />
        ) : filtered.length === 0 ? (
          <div className="text-center py-12">
            <p className="text-sm font-semibold text-plum">No jobs match these filters</p>
            <p className="text-xs text-muted mt-1">Try another status, platform or search term.</p>
            <Button variant="secondary" size="sm" className="mt-3" onClick={clearFilters}>
              Clear filters
            </Button>
          </div>
        ) : (
          <>
            <DataTable keyField="job_id" columns={columns} rows={pageRows} />
            <Pagination
              page={page}
              pageSize={pageSize}
              total={filtered.length}
              onPageChange={setPage}
              onPageSizeChange={setPageSize}
            />
          </>
        )}
      </Card>

      <JobDetailsDrawer
        job={selectedJob}
        onClose={closeDrawer}
        onCancel={handleCancel}
        cancelling={selectedJob ? cancelling === selectedJob.job_id : false}
      />
    </div>
  );
}
