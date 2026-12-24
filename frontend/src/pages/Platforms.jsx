import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import PageHeader from "../components/PageHeader.jsx";
import Card from "../components/Card.jsx";
import LoadingSpinner from "../components/LoadingSpinner.jsx";
import { listPlatforms, getConfigSchema, categoryOf } from "../api/platforms.js";
import Tooltip from "../components/Tooltip.jsx";

export default function Platforms() {
  const [platforms, setPlatforms] = useState(null);
  const [statusByPlatform, setStatusByPlatform] = useState({});

  useEffect(() => {
    listPlatforms().then(async (names) => {
      setPlatforms(names);
      for (const name of names) {
        try {
          const schema = await getConfigSchema(name);
          setStatusByPlatform((prev) => ({ ...prev, [name]: { ok: true, fieldCount: schema.fields.length } }));
        } catch (err) {
          setStatusByPlatform((prev) => ({ ...prev, [name]: { ok: false, error: err.message } }));
        }
      }
    });
  }, []);

  if (!platforms) return <LoadingSpinner label="Loading platforms…" />;

  const groups = {
    "E-commerce": platforms.filter((p) => categoryOf(p) === "E-commerce"),
    "Social Media": platforms.filter((p) => categoryOf(p) === "Social Media"),
    "News & Media": platforms.filter((p) => categoryOf(p) === "News & Media"),
  };

  return (
    <div>
      <PageHeader title="Platforms" breadcrumb="Workspace / Platforms" />

      {Object.entries(groups).map(([group, names]) => (
        <Card key={group} title={group} className="mb-4">
          <div className="grid grid-cols-2 md:grid-cols-3 gap-3">
            {names.map((name) => {
              const status = statusByPlatform[name];
              return (
                <Link
                  key={name}
                  to={`/platforms/${name}`}
                  className="rounded-xl border border-violet/15 bg-lilac/30 p-4 flex flex-col gap-2 hover:border-violet/40 hover:bg-lilac/50 transition-colors"
                >
                  <div className="flex items-center justify-between">
                    <span className="font-semibold capitalize text-plum">{name}</span>
                    {status === undefined && <span className="text-xs text-plum/40">checking…</span>}
                    {status?.ok && (
                      <span className="text-xs font-semibold px-2.5 py-1 rounded-full bg-emerald-100 text-emerald-700">
                        Configured
                      </span>
                    )}
                    {status?.ok === false && (
                      <Tooltip content={status.error}>
                        <span className="text-xs font-semibold px-2.5 py-1 rounded-full bg-red-100 text-red-700 cursor-help">
                          Unavailable
                        </span>
                      </Tooltip>
                    )}
                  </div>
                  <p className="text-xs text-plum/50">
                    {status?.ok
                      ? `${status.fieldCount} configurable option${status.fieldCount === 1 ? "" : "s"}`
                      : status?.ok === false
                      ? "Config schema unavailable"
                      : "—"}
                  </p>
                </Link>
              );
            })}
          </div>
        </Card>
      ))}
    </div>
  );
}
