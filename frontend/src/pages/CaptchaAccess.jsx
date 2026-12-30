import { useCallback, useState } from "react";
import PageHeader from "../components/PageHeader.jsx";
import Alert from "../components/Alert.jsx";
import Badge from "../components/Badge.jsx";
import Button from "../components/Button.jsx";
import Card from "../components/Card.jsx";
import DataTable from "../components/DataTable.jsx";
import DateTime from "../components/DateTime.jsx";
import LiveText from "../components/LiveText.jsx";
import PlatformTag from "../components/PlatformTag.jsx";
import SegmentedControl from "../components/SegmentedControl.jsx";
import Tooltip from "../components/Tooltip.jsx";
import { formatDuration } from "../lib/formatTime.js";
import { humanize } from "../lib/labels.js";
import { usePolledState, usePolling } from "../lib/usePolling.js";
import {
  listChallengeHistory,
  resolveChallenge,
  failChallenge,
  listAnomalies,
  acknowledgeAnomaly,
  startInstagramLogin,
  getInstagramLoginStatus,
  startAmazonLogin,
  getAmazonLoginStatus,
  startAlibabaVerify,
  getAlibabaVerifyStatus,
  startSamsungVerify,
  getSamsungVerifyStatus,
  startTwitterLogin,
  getTwitterLoginStatus,
} from "../api/captcha.js";
import { cancelJob } from "../api/jobs.js";
import { interventionTypeLabel, remainingTime } from "../lib/interventionLabels.js";

// Platforms whose login/verification can be done in a browser window opened
// from this page, and the challenge type each one handles.
const LOGIN = { type: "AUTHENTICATION_REQUIRED", action: "Log in now" };
const VERIFY = { type: "CAPTCHA_REQUIRED", action: "Verify now" };
const BROWSER_FLOWS = {
  instagram: { ...LOGIN, title: "Instagram login", start: startInstagramLogin, status: getInstagramLoginStatus },
  amazon: {
    ...LOGIN, title: "Amazon login", status: getAmazonLoginStatus,
    start: (challenge) => startAmazonLogin(challenge.access?.marketplace),
  },
  alibaba: { ...VERIFY, title: "Alibaba verification", start: startAlibabaVerify, status: getAlibabaVerifyStatus },
  samsung: { ...VERIFY, title: "Samsung verification", start: startSamsungVerify, status: getSamsungVerifyStatus },
  twitter: { ...LOGIN, title: "X (Twitter) login", start: startTwitterLogin, status: getTwitterLoginStatus },
};

/** State of every browser login/verification window. A platform's status is
 * polled only while its window is open; `onClosed` runs when one closes. */
function useBrowserFlows(onClosed) {
  const [statuses, setStatuses] = useState({});
  const setStatus = (platform, status) => setStatuses((prev) => ({ ...prev, [platform]: status }));
  const active = Object.keys(statuses).filter((p) => statuses[p]?.active);

  usePolling(
    () => Promise.all(active.map(async (platform) => {
      const status = await BROWSER_FLOWS[platform].status().catch(() => null);
      if (!status) return;
      setStatus(platform, status);
      if (!status.active) onClosed();
    })),
    3000,
    { enabled: active.length > 0, immediate: false },
  );

  async function start(challenge) {
    const { platform } = challenge;
    setStatus(
      platform,
      await BROWSER_FLOWS[platform].start(challenge).catch((err) => ({ started: false, message: err.message })),
    );
  }

  return { statuses, start };
}

function DetailText({ value, detail }) {
  const items = detail.filter((d) => d.text);
  if (!items.length) return <span>{value}</span>;
  return (
    <Tooltip content={items}>
      <span tabIndex={0} className="cursor-help underline decoration-dotted decoration-muted/60 underline-offset-4">
        {value}
      </span>
    </Tooltip>
  );
}

const PLATFORM_COLUMN = { key: "platform", label: "Platform", render: (r) => <PlatformTag platform={r.platform} /> };
const JOB_COLUMN = { key: "job_id", label: "Job", className: "max-w-[130px] text-muted" };

const HISTORY_COLUMNS = [
  PLATFORM_COLUMN,
  JOB_COLUMN,
  { key: "challenge_type", label: "Challenge", render: (r) => interventionTypeLabel(r.challenge_type) },
  { key: "state", label: "Outcome", render: (r) => <Badge status={r.state} /> },
  { key: "detected_at", label: "Detected", render: (r) => <DateTime value={r.detected_at} /> },
  { key: "resolved_at", label: "Resolved", render: (r) => <DateTime value={r.resolved_at} /> },
];

/** `challenges`: the pending requests App.jsx already polls; `onRefresh`
 * re-reads them now. */
export default function CaptchaAccess({ challenges, onRefresh }) {
  const [view, setView] = useState("active");
  const [history, setHistory] = usePolledState(null);
  const [anomalies, setAnomalies] = usePolledState(null);
  const [busy, setBusy] = useState(null);
  const [error, setError] = useState(null);
  const { statuses, start } = useBrowserFlows(onRefresh);

  const loadHistory = useCallback(
    () => listChallengeHistory().then(setHistory).catch((err) => setError(`Could not load the history: ${err.message}`)),
    [setHistory],
  );
  const loadAnomalies = useCallback(
    () => listAnomalies().then(setAnomalies).catch((err) => setError(`Could not load anomalies: ${err.message}`)),
    [setAnomalies],
  );
  usePolling(loadHistory, 15000, { enabled: view === "history" });
  usePolling(loadAnomalies, 30000);

  async function run(id, action, reload) {
    setBusy(id);
    setError(null);
    try {
      await action();
      await reload();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(null);
    }
  }

  const pendingColumns = [
    PLATFORM_COLUMN,
    JOB_COLUMN,
    {
      key: "challenge_type",
      label: "Challenge",
      render: (r) => (
        <DetailText
          value={interventionTypeLabel(r.challenge_type)}
          detail={[
            { label: "how to resolve", text: r.access?.instructions },
            { label: "reason", text: r.reason },
            { label: "notes", text: r.notes },
          ]}
        />
      ),
    },
    { key: "state", label: "State", render: (r) => <Badge status={r.state} /> },
    {
      key: "detected_at",
      label: "Waiting",
      render: (r) => <span className="tabular-nums"><LiveText render={() => formatDuration(r.detected_at)} /></span>,
    },
    {
      key: "wait_deadline_at",
      label: "Time left",
      render: (r) => (
        <span className="tabular-nums"><LiveText render={() => humanize(remainingTime(r.wait_deadline_at)) || "—"} /></span>
      ),
    },
    {
      key: "actions",
      label: "",
      render: (r) => {
        const flow = BROWSER_FLOWS[r.platform];
        const open = statuses[r.platform]?.active;
        return (
          <div className="flex gap-1.5 justify-end">
            {flow?.type === r.challenge_type && (
              <Button size="sm" disabled={open} onClick={() => start(r)}>
                {open ? "Browser open…" : flow.action}
              </Button>
            )}
            <Button
              size="sm" variant="secondary" disabled={busy === r._id}
              onClick={() => run(r._id, () => resolveChallenge(r._id, "Resolved from CAPTCHA & Access screen"), onRefresh)}
            >
              Resolved
            </Button>
            <Button
              size="sm" variant="danger" disabled={busy === r._id}
              onClick={() => run(r._id, () => failChallenge(r._id, "Marked failed from CAPTCHA & Access screen"), onRefresh)}
            >
              Failed
            </Button>
            <Button
              size="sm" variant="ghost" disabled={busy === r.job_id}
              onClick={() => run(r.job_id, () => cancelJob(r.job_id), onRefresh)}
            >
              Cancel job
            </Button>
          </div>
        );
      },
    },
  ];

  const anomalyColumns = [
    PLATFORM_COLUMN,
    {
      key: "anomaly_type",
      label: "Type",
      className: "max-w-[280px]",
      render: (r) => (
        <DetailText
          value={humanize(r.anomaly_type)}
          detail={[
            { label: "evidence", text: r.evidence },
            { label: "expected", text: r.expected_value && String(r.expected_value) },
            { label: "observed", text: r.observed_value && String(r.observed_value) },
            { label: "action", text: r.recommended_action },
          ]}
        />
      ),
    },
    { key: "severity", label: "Severity", render: (r) => <Badge status={r.severity} /> },
    { key: "status", label: "Status", render: (r) => <Badge status={r.status} /> },
    { key: "created_at", label: "Detected", render: (r) => <DateTime value={r.created_at} /> },
    {
      key: "actions",
      label: "",
      render: (r) =>
        r.status !== "acknowledged" && (
          <div className="flex justify-end">
            <Button
              size="sm" variant="secondary" disabled={busy === r._id}
              onClick={() => run(r._id, () => acknowledgeAnomaly(r._id), loadAnomalies)}
            >
              Acknowledge
            </Button>
          </div>
        ),
    },
  ];

  return (
    <div>
      <PageHeader title="CAPTCHA & Access" description="Jobs that need you to log in or pass a check, and blocking patterns." />

      {error && <Alert tone="error" className="mb-3">{error}</Alert>}
      {Object.entries(statuses).map(([platform, status]) => status?.message && (
        <Alert key={platform} className="mb-3">
          <span className="font-semibold">
            {BROWSER_FLOWS[platform].title}{status.marketplace ? ` (${status.marketplace})` : ""}:
          </span>{" "}
          {status.message}
        </Alert>
      ))}

      <Card
        title="Verification requests"
        subtitle="Jobs paused until a person logs in or passes a check"
        className="mb-4"
        actions={
          <SegmentedControl
            label="Requests to show"
            value={view}
            onChange={setView}
            options={[
              { value: "active", label: `Active (${challenges.length})` },
              { value: "history", label: "History" },
            ]}
          />
        }
      >
        {view === "history" ? (
          <DataTable
            key="history"
            keyField="_id"
            loading={!history}
            paginate={10}
            emptyMessage="No verification history yet."
            columns={HISTORY_COLUMNS}
            rows={history}
          />
        ) : (
          <DataTable
            key="active"
            keyField="_id"
            emptyMessage="Nothing is waiting for you right now."
            columns={pendingColumns}
            rows={challenges}
          />
        )}
      </Card>

      <Card title="Access anomalies" subtitle="Unusual block or rate-limit patterns by platform">
        <DataTable
          keyField="_id"
          loading={!anomalies}
          paginate={10}
          emptyMessage="No access anomalies recorded."
          columns={anomalyColumns}
          rows={anomalies}
        />
      </Card>
    </div>
  );
}
