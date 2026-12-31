import { useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import PageLayout from "../components/PageLayout.jsx";
import Alert from "../components/Alert.jsx";
import Badge from "../components/Badge.jsx";
import Card from "../components/Card.jsx";
import EmptyState from "../components/EmptyState.jsx";
import LoadingSpinner from "../components/LoadingSpinner.jsx";
import { getConfigSchema } from "../api/platforms.js";
import { platformLabel } from "../lib/labels.js";

const TYPE_LABELS = {
  boolean: "Yes / No",
  integer: "Whole number",
  decimal: "Number",
  string: "Text",
  enum: "Choose one",
  array: "List of values",
};

function fieldConstraints(field) {
  const parts = [];
  const v = field.validation || {};
  if (v.required) parts.push("required");
  if (v.minimum != null) parts.push(`min ${v.minimum}`);
  if (v.maximum != null) parts.push(`max ${v.maximum}`);
  if (v.min_length != null) parts.push(`min length ${v.min_length}`);
  if (v.max_length != null) parts.push(`max length ${v.max_length}`);
  if (field.default != null && field.default !== "") parts.push(`default: ${JSON.stringify(field.default)}`);
  return parts.join(" · ");
}

function OptionCard({ field }) {
  const constraints = fieldConstraints(field);
  return (
    <div className="rounded-xl border border-violet/20 p-4">
      <div className="flex items-start justify-between gap-2">
        <span className="text-sm font-semibold text-plum">{field.label}</span>
        <Badge>{TYPE_LABELS[field.type] || field.type}</Badge>
      </div>
      <code className="text-xs text-muted">{field.name}</code>
      {field.description && <p className="text-sm text-plum/80 mt-1.5">{field.description}</p>}
      {field.type === "enum" && field.options?.length > 0 && (
        <div className="flex flex-wrap gap-1.5 mt-2">
          {field.options.map((opt) => (
            <span key={opt.value} className="text-xs px-2 py-0.5 rounded-md bg-lilac text-muted">{opt.label}</span>
          ))}
        </div>
      )}
      {constraints && <p className="text-xs text-muted mt-2">{constraints}</p>}
    </div>
  );
}

export default function PlatformDetail() {
  const { platform } = useParams();
  const [schema, setSchema] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    let cancelled = false;
    setSchema(null);
    setError(null);
    getConfigSchema(platform)
      .then((s) => !cancelled && setSchema(s))
      .catch((err) => !cancelled && setError(err.message));
    return () => { cancelled = true; };
  }, [platform]);

  return (
    <PageLayout
      title={platformLabel(platform)}
      back={
        <Link to="/platforms" className="block w-fit text-xs text-violet-600 font-medium hover:underline underline-offset-2">
          ← All platforms
        </Link>
      }
    >
      <Card
        fill
        title="Configurable options"
        subtitle="These are the per-platform settings available when you start a New Extraction for this platform."
      >
        {error && <Alert tone="error">Could not load this platform's options: {error}</Alert>}
        {!schema && !error && <LoadingSpinner label="Loading configuration…" />}
        {schema?.fields.length === 0 && <EmptyState message="This platform has no extra configurable options." />}
        {schema?.fields.length > 0 && (
          <div className="flex-1 min-h-0 overflow-y-auto grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-3 content-start">
            {schema.fields.map((field) => <OptionCard key={field.name} field={field} />)}
          </div>
        )}
      </Card>
    </PageLayout>
  );
}
