import { useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import PageHeader from "../components/PageHeader.jsx";
import Card from "../components/Card.jsx";
import LoadingSpinner from "../components/LoadingSpinner.jsx";
import { getConfigSchema } from "../api/platforms.js";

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

export default function PlatformDetail() {
  const { platform } = useParams();
  const [schema, setSchema] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    setSchema(null);
    setError(null);
    getConfigSchema(platform)
      .then(setSchema)
      .catch((err) => setError(err.message));
  }, [platform]);

  return (
    <div>
      <PageHeader
        title={<span className="capitalize">{platform}</span>}
        breadcrumb={
          <>
            <Link
              to="/platforms"
              className="inline-flex items-center gap-1 text-violet font-medium hover:text-plum hover:underline underline-offset-2"
            >
              <span aria-hidden="true">←</span> Workspace / Platforms
            </Link>{" "}
            / <span className="capitalize">{platform}</span>
          </>
        }
      />

      <Card
        title="Configurable options"
        subtitle="These are the per-platform settings available when you start a New Extraction for this platform."
      >
        {error && <p className="text-sm text-coral">Could not load this platform's options: {error}</p>}
        {!schema && !error && <LoadingSpinner label="Loading configuration…" />}
        {schema && schema.fields.length === 0 && (
          <p className="text-sm text-plum/50">This platform has no extra configurable options.</p>
        )}
        {schema && schema.fields.length > 0 && (
          <div className="divide-y divide-violet/10">
            {schema.fields.map((field) => (
              <div key={field.name} className="py-4 first:pt-0 last:pb-0">
                <div className="flex items-center gap-2 flex-wrap">
                  <span className="font-semibold text-plum">{field.label}</span>
                  <span className="text-xs font-semibold px-2 py-0.5 rounded-full bg-violet/15 text-plum">
                    {TYPE_LABELS[field.type] || field.type}
                  </span>
                  <code className="text-xs text-plum/40">{field.name}</code>
                </div>
                {field.description && (
                  <p className="text-sm text-plum/70 mt-1">{field.description}</p>
                )}
                {field.type === "enum" && field.options?.length > 0 && (
                  <div className="flex flex-wrap gap-1.5 mt-2">
                    {field.options.map((opt) => (
                      <span key={opt.value} className="text-xs px-2 py-0.5 rounded-full bg-lilac/60 text-plum/70">
                        {opt.label}
                      </span>
                    ))}
                  </div>
                )}
                {fieldConstraints(field) && (
                  <p className="text-xs text-plum/40 mt-1.5">{fieldConstraints(field)}</p>
                )}
              </div>
            ))}
          </div>
        )}
      </Card>
    </div>
  );
}
