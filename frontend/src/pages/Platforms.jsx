import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import PageHeader from "../components/PageHeader.jsx";
import Alert from "../components/Alert.jsx";
import Button from "../components/Button.jsx";
import Card from "../components/Card.jsx";
import LoadingSpinner from "../components/LoadingSpinner.jsx";
import Tooltip from "../components/Tooltip.jsx";
import { listPlatforms, getConfigSchema, categoryOf } from "../api/platforms.js";
import { platformLabel } from "../lib/labels.js";

const GROUPS = ["E-commerce", "Social Media", "News & Media"];

function PlatformCard({ name, status }) {
  return (
    <Link
      to={`/platforms/${name}`}
      className="rounded-xl border border-violet/25 p-4 flex items-center gap-3 hover:border-violet-500 hover:bg-violet-50/60 transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-violet-500"
    >
      <span
        className="w-10 h-10 rounded-xl bg-violet-50 text-violet-700 font-bold flex items-center justify-center shrink-0"
        aria-hidden="true"
      >
        {platformLabel(name)[0]}
      </span>
      <span className="min-w-0 flex-1">
        <span className="block text-sm font-semibold text-plum">{platformLabel(name)}</span>
        <span className="block text-xs text-muted">
          {!status
            ? "Checking…"
            : status.ok
              ? `${status.fieldCount} configurable option${status.fieldCount === 1 ? "" : "s"}`
              : "Options could not be loaded"}
        </span>
      </span>
      {status && (status.ok ? (
        <span className="text-xs font-semibold px-2.5 py-1 rounded-full bg-emerald-100 text-emerald-700">Configured</span>
      ) : (
        <Tooltip content={status.error}>
          <span className="text-xs font-semibold px-2.5 py-1 rounded-full bg-red-100 text-red-700">Unavailable</span>
        </Tooltip>
      ))}
    </Link>
  );
}

export default function Platforms() {
  const [platforms, setPlatforms] = useState(null);
  const [error, setError] = useState(null);
  const [statuses, setStatuses] = useState({});

  const load = useCallback(async () => {
    setError(null);
    try {
      const names = await listPlatforms();
      setPlatforms(names);
      // All at once; each card updates as soon as its own answer arrives.
      names.forEach((name) =>
        getConfigSchema(name)
          .then((schema) => ({ ok: true, fieldCount: schema.fields.length }))
          .catch((err) => ({ ok: false, error: err.message }))
          .then((status) => setStatuses((prev) => ({ ...prev, [name]: status }))),
      );
    } catch (err) {
      setError(err.message);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  return (
    <div>
      <PageHeader title="Platforms" description="Where data can be collected from. Open one to see its options." />
      {error && (
        <Alert tone="error" action={<Button size="sm" variant="secondary" onClick={load}>Try again</Button>}>
          Could not load platforms: {error}
        </Alert>
      )}
      {!platforms && !error && <LoadingSpinner label="Loading platforms…" />}
      {platforms && GROUPS.map((group) => (
        <Card key={group} title={group} className="mb-4">
          <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-3 gap-3">
            {platforms.filter((p) => categoryOf(p) === group).map((name) => (
              <PlatformCard key={name} name={name} status={statuses[name]} />
            ))}
          </div>
        </Card>
      ))}
    </div>
  );
}
