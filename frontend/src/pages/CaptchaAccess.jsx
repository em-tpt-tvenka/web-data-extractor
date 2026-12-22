import { useEffect, useState } from "react";
import PageHeader from "../components/PageHeader.jsx";
import Card from "../components/Card.jsx";
import DataTable from "../components/DataTable.jsx";
import Button from "../components/Button.jsx";
import Tooltip from "../components/Tooltip.jsx";
import { formatIST } from "../lib/formatTime.js";
import {
  listPendingChallenges,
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

function waitingFor(detectedAt) {
  if (!detectedAt) return "—";
  const ms = Date.now() - new Date(detectedAt).getTime();
  const minutes = Math.max(0, Math.round(ms / 60000));
  return minutes < 60 ? `${minutes}m` : `${Math.round(minutes / 60)}h ${minutes % 60}m`;
}

const HISTORY_STATE_STYLES = {
  RESOLVED: "bg-emerald-100 text-emerald-700",
  VERIFICATION_COMPLETED: "bg-emerald-100 text-emerald-700",
  FAILED: "bg-red-100 text-red-700",
  TIMED_OUT: "bg-amber-100 text-amber-700",
  CANCELLED: "bg-plum/10 text-plum/60",
};

function DetailText({ value, detail }) {
  if (!detail || !detail.length) return <span>{value}</span>;
  return (
    <Tooltip content={detail}>
      <span className="cursor-help underline decoration-dotted decoration-plum/40 underline-offset-4">
        {value}
      </span>
    </Tooltip>
  );
}

export default function CaptchaAccess() {
  const [challenges, setChallenges] = useState([]);
  const [history, setHistory] = useState([]);
  const [showHistory, setShowHistory] = useState(false);
  const [anomalies, setAnomalies] = useState([]);
  const [busy, setBusy] = useState(null);
  const [igLoginStatus, setIgLoginStatus] = useState(null);
  const [amazonLoginStatus, setAmazonLoginStatus] = useState(null);
  const [alibabaVerifyStatus, setAlibabaVerifyStatus] = useState(null);
  const [samsungVerifyStatus, setSamsungVerifyStatus] = useState(null);
  const [twitterLoginStatus, setTwitterLoginStatus] = useState(null);

  function refresh() {
    listPendingChallenges().then(setChallenges).catch(() => setChallenges([]));
    listChallengeHistory().then(setHistory).catch(() => setHistory([]));
    listAnomalies().then(setAnomalies).catch(() => setAnomalies([]));
  }

  useEffect(() => {
    refresh();
    const t = setInterval(refresh, 8000);
    return () => clearInterval(t);
  }, []);

  useEffect(() => {
    // Only poll the Instagram login window's status while it's open --
    // harmless the rest of the time, but no need to hit it every tick.
    if (!igLoginStatus?.active) return;
    const t = setInterval(async () => {
      const s = await getInstagramLoginStatus().catch(() => null);
      if (s) setIgLoginStatus(s);
      if (s && !s.active) refresh();
    }, 3000);
    return () => clearInterval(t);
  }, [igLoginStatus?.active]);

  async function handleInstagramLogin() {
    const s = await startInstagramLogin().catch((err) => ({ started: false, message: String(err) }));
    setIgLoginStatus(s);
  }

  useEffect(() => {
    // Only poll the Amazon login window's status while it's open.
    if (!amazonLoginStatus?.active) return;
    const t = setInterval(async () => {
      const s = await getAmazonLoginStatus().catch(() => null);
      if (s) setAmazonLoginStatus(s);
      if (s && !s.active) refresh();
    }, 3000);
    return () => clearInterval(t);
  }, [amazonLoginStatus?.active]);

  async function handleAmazonLogin(marketplace) {
    const s = await startAmazonLogin(marketplace).catch((err) => ({ started: false, message: String(err) }));
    setAmazonLoginStatus(s);
  }

  useEffect(() => {
    // Only poll the Alibaba verification window's status while it's open.
    if (!alibabaVerifyStatus?.active) return;
    const t = setInterval(async () => {
      const s = await getAlibabaVerifyStatus().catch(() => null);
      if (s) setAlibabaVerifyStatus(s);
      if (s && !s.active) refresh();
    }, 3000);
    return () => clearInterval(t);
  }, [alibabaVerifyStatus?.active]);

  async function handleAlibabaVerify() {
    const s = await startAlibabaVerify().catch((err) => ({ started: false, message: String(err) }));
    setAlibabaVerifyStatus(s);
  }

  useEffect(() => {
    // Only poll the Samsung verification window's status while it's open.
    if (!samsungVerifyStatus?.active) return;
    const t = setInterval(async () => {
      const s = await getSamsungVerifyStatus().catch(() => null);
      if (s) setSamsungVerifyStatus(s);
      if (s && !s.active) refresh();
    }, 3000);
    return () => clearInterval(t);
  }, [samsungVerifyStatus?.active]);

  async function handleSamsungVerify() {
    const s = await startSamsungVerify().catch((err) => ({ started: false, message: String(err) }));
    setSamsungVerifyStatus(s);
  }

  useEffect(() => {
    // Only poll the Twitter login window's status while it's open.
    if (!twitterLoginStatus?.active) return;
    const t = setInterval(async () => {
      const s = await getTwitterLoginStatus().catch(() => null);
      if (s) setTwitterLoginStatus(s);
      if (s && !s.active) refresh();
    }, 3000);
    return () => clearInterval(t);
  }, [twitterLoginStatus?.active]);

  async function handleTwitterLogin() {
    const s = await startTwitterLogin().catch((err) => ({ started: false, message: String(err) }));
    setTwitterLoginStatus(s);
  }

  async function handleAction(id, action) {
    setBusy(id);
    try {
      if (action === "resolve") await resolveChallenge(id, "Resolved from CAPTCHA & Access screen");
      else await failChallenge(id, "Marked failed from CAPTCHA & Access screen");
      refresh();
    } finally {
      setBusy(null);
    }
  }

  async function handleCancelJob(jobId) {
    setBusy(jobId);
    try {
      await cancelJob(jobId);
      refresh();
    } finally {
      setBusy(null);
    }
  }

  async function handleAcknowledge(id) {
    setBusy(id);
    try {
      await acknowledgeAnomaly(id);
      refresh();
    } finally {
      setBusy(null);
    }
  }

  return (
    <div>
      <PageHeader title="CAPTCHA & Access" breadcrumb="Workspace / CAPTCHA & Access" />

      {igLoginStatus?.message && (
        <div className="mb-3 rounded-lg bg-plum/5 px-3.5 py-2 text-sm text-plum/80">
          Instagram login: {igLoginStatus.message}
        </div>
      )}

      {amazonLoginStatus?.message && (
        <div className="mb-3 rounded-lg bg-plum/5 px-3.5 py-2 text-sm text-plum/80">
          Amazon login{amazonLoginStatus.marketplace ? ` (${amazonLoginStatus.marketplace})` : ""}: {amazonLoginStatus.message}
        </div>
      )}

      {alibabaVerifyStatus?.message && (
        <div className="mb-3 rounded-lg bg-plum/5 px-3.5 py-2 text-sm text-plum/80">
          Alibaba verification: {alibabaVerifyStatus.message}
        </div>
      )}

      {samsungVerifyStatus?.message && (
        <div className="mb-3 rounded-lg bg-plum/5 px-3.5 py-2 text-sm text-plum/80">
          Samsung verification: {samsungVerifyStatus.message}
        </div>
      )}

      {twitterLoginStatus?.message && (
        <div className="mb-3 rounded-lg bg-plum/5 px-3.5 py-2 text-sm text-plum/80">
          Twitter login: {twitterLoginStatus.message}
        </div>
      )}

      <Card
        title="Pending challenges"
        subtitle="Jobs paused waiting on human verification"
        className="mb-4"
        actions={
          <div className="flex gap-2">
            <Button variant={showHistory ? "secondary" : "primary"} onClick={() => setShowHistory(false)}>
              Active
            </Button>
            <Button variant={showHistory ? "primary" : "secondary"} onClick={() => setShowHistory(true)}>
              History
            </Button>
          </div>
        }
      >
        {showHistory ? (
          <DataTable
            keyField="_id"
            emptyMessage="No intervention history yet."
            columns={[
              { key: "platform", label: "Platform", render: (r) => <span className="capitalize">{r.platform}</span> },
              { key: "job_id", label: "Job" },
              {
                key: "challenge_type",
                label: "Challenge type",
                render: (r) => interventionTypeLabel(r.challenge_type),
              },
              {
                key: "state",
                label: "Outcome",
                render: (r) => (
                  <span
                    className={`text-xs font-semibold px-2.5 py-1 rounded-full whitespace-nowrap ${
                      HISTORY_STATE_STYLES[r.state] || "bg-plum/10 text-plum/70"
                    }`}
                  >
                    {r.state.replaceAll("_", " ")}
                  </span>
                ),
              },
              { key: "detected_at", label: "Detected", render: (r) => formatIST(r.detected_at) },
              { key: "resolved_at", label: "Resolved", render: (r) => formatIST(r.resolved_at) },
            ]}
            rows={history}
          />
        ) : (
          <DataTable
            keyField="_id"
            emptyMessage="No pending CAPTCHA/verification challenges right now."
            columns={[
              { key: "platform", label: "Platform", render: (r) => <span className="capitalize">{r.platform}</span> },
              { key: "job_id", label: "Job" },
              {
                key: "challenge_type",
                label: "Challenge type",
                render: (r) => (
                  <DetailText
                    value={interventionTypeLabel(r.challenge_type)}
                    detail={[
                      r.access?.instructions && { label: "how to resolve", text: r.access.instructions },
                    ].filter(Boolean)}
                  />
                ),
              },
              {
                key: "state",
                label: "State",
                render: (r) => (
                  <DetailText
                    value={r.state}
                    detail={[
                      r.reason && { label: "reason", text: r.reason },
                      r.notes && { label: "notes", text: r.notes },
                    ].filter(Boolean)}
                  />
                ),
              },
              { key: "detected_at", label: "Waiting", render: (r) => waitingFor(r.detected_at) },
              {
                key: "wait_deadline_at",
                label: "Time left",
                render: (r) => remainingTime(r.wait_deadline_at) || "—",
              },
              {
                key: "actions",
                label: "",
                render: (r) => (
                  <div className="flex gap-1.5 items-center">
                    {r.platform === "instagram" && r.challenge_type === "AUTHENTICATION_REQUIRED" && (
                      <Button
                        size="sm"
                        variant="primary"
                        disabled={igLoginStatus?.active}
                        onClick={handleInstagramLogin}
                      >
                        {igLoginStatus?.active ? "Browser open…" : "Log in now"}
                      </Button>
                    )}
                    {r.platform === "amazon" && r.challenge_type === "AUTHENTICATION_REQUIRED" && (
                      <Button
                        size="sm"
                        variant="primary"
                        disabled={amazonLoginStatus?.active}
                        onClick={() => handleAmazonLogin(r.access?.marketplace)}
                      >
                        {amazonLoginStatus?.active ? "Browser open…" : "Log in now"}
                      </Button>
                    )}
                    {r.platform === "alibaba" && r.challenge_type === "CAPTCHA_REQUIRED" && (
                      <Button
                        size="sm"
                        variant="primary"
                        disabled={alibabaVerifyStatus?.active}
                        onClick={handleAlibabaVerify}
                      >
                        {alibabaVerifyStatus?.active ? "Browser open…" : "Verify now"}
                      </Button>
                    )}
                    {r.platform === "samsung" && r.challenge_type === "CAPTCHA_REQUIRED" && (
                      <Button
                        size="sm"
                        variant="primary"
                        disabled={samsungVerifyStatus?.active}
                        onClick={handleSamsungVerify}
                      >
                        {samsungVerifyStatus?.active ? "Browser open…" : "Verify now"}
                      </Button>
                    )}
                    {r.platform === "twitter" && r.challenge_type === "AUTHENTICATION_REQUIRED" && (
                      <Button
                        size="sm"
                        variant="primary"
                        disabled={twitterLoginStatus?.active}
                        onClick={handleTwitterLogin}
                      >
                        {twitterLoginStatus?.active ? "Browser open…" : "Log in now"}
                      </Button>
                    )}
                    <Button
                      size="sm"
                      variant="secondary"
                      disabled={busy === r._id}
                      onClick={() => handleAction(r._id, "resolve")}
                    >
                      Resolved
                    </Button>
                    <Button
                      size="sm"
                      variant="danger"
                      disabled={busy === r._id}
                      onClick={() => handleAction(r._id, "fail")}
                    >
                      Failed
                    </Button>
                    <Button
                      size="sm"
                      variant="ghost"
                      disabled={busy === r.job_id}
                      onClick={() => handleCancelJob(r.job_id)}
                    >
                      Cancel job
                    </Button>
                  </div>
                ),
              },
            ]}
            rows={challenges}
          />
        )}
      </Card>

      <Card title="Access anomalies" subtitle="Unusual block/rate-limit patterns by platform">
        <DataTable
          keyField="_id"
          emptyMessage="No access anomalies recorded."
          columns={[
            { key: "platform", label: "Platform", render: (r) => <span className="capitalize">{r.platform}</span> },
            { key: "status", label: "Status" },
            {
              key: "anomaly_type",
              label: "Type",
              render: (r) => (
                <DetailText
                  value={r.anomaly_type}
                  detail={[
                    r.evidence && { label: "evidence", text: r.evidence },
                    r.expected_value && { label: "expected", text: String(r.expected_value) },
                    r.observed_value && { label: "observed", text: String(r.observed_value) },
                  ].filter(Boolean)}
                />
              ),
            },
            {
              key: "severity",
              label: "Severity",
              render: (r) => (
                <DetailText
                  value={r.severity}
                  detail={[
                    r.recommended_action && { label: "action", text: r.recommended_action },
                  ].filter(Boolean)}
                />
              ),
            },
            {
              key: "actions",
              label: "",
              render: (r) =>
                r.status !== "acknowledged" && (
                  <Button size="sm" variant="secondary" disabled={busy === r._id} onClick={() => handleAcknowledge(r._id)}>
                    Acknowledge
                  </Button>
                ),
            },
          ]}
          rows={anomalies}
        />
      </Card>
    </div>
  );
}
