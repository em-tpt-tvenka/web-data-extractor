import { useEffect, useState } from "react";
import PageHeader from "../components/PageHeader.jsx";
import Card from "../components/Card.jsx";
import DataTable from "../components/DataTable.jsx";
import Button from "../components/Button.jsx";
import Tooltip from "../components/Tooltip.jsx";
import {
  listPendingChallenges,
  resolveChallenge,
  failChallenge,
  listAnomalies,
  acknowledgeAnomaly,
} from "../api/captcha.js";

function waitingFor(detectedAt) {
  if (!detectedAt) return "—";
  const ms = Date.now() - new Date(detectedAt).getTime();
  const minutes = Math.max(0, Math.round(ms / 60000));
  return minutes < 60 ? `${minutes}m` : `${Math.round(minutes / 60)}h ${minutes % 60}m`;
}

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
  const [anomalies, setAnomalies] = useState([]);
  const [busy, setBusy] = useState(null);

  function refresh() {
    listPendingChallenges().then(setChallenges).catch(() => setChallenges([]));
    listAnomalies().then(setAnomalies).catch(() => setAnomalies([]));
  }

  useEffect(() => {
    refresh();
    const t = setInterval(refresh, 8000);
    return () => clearInterval(t);
  }, []);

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

      <Card
        title="Pending challenges"
        subtitle="Jobs paused waiting on human verification"
        className="mb-6"
      >
        <DataTable
          keyField="_id"
          emptyMessage="No pending CAPTCHA/verification challenges right now."
          columns={[
            { key: "platform", label: "Platform", render: (r) => <span className="capitalize">{r.platform}</span> },
            { key: "job_id", label: "Job" },
            { key: "challenge_type", label: "Challenge type" },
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
              key: "actions",
              label: "",
              render: (r) => (
                <div className="flex gap-2">
                  <Button
                    variant="primary"
                    disabled={busy === r._id}
                    onClick={() => handleAction(r._id, "resolve")}
                  >
                    Mark resolved
                  </Button>
                  <Button
                    variant="danger"
                    disabled={busy === r._id}
                    onClick={() => handleAction(r._id, "fail")}
                  >
                    Mark failed
                  </Button>
                </div>
              ),
            },
          ]}
          rows={challenges}
        />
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
                  <Button variant="secondary" disabled={busy === r._id} onClick={() => handleAcknowledge(r._id)}>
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
