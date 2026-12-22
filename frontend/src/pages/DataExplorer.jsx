import { useEffect, useState } from "react";
import PageHeader from "../components/PageHeader.jsx";
import Card from "../components/Card.jsx";
import DataTable from "../components/DataTable.jsx";
import Button from "../components/Button.jsx";
import LoadingSpinner from "../components/LoadingSpinner.jsx";
import { listRecords } from "../api/records.js";
import { ECOMMERCE_PLATFORMS, SOCIAL_PLATFORMS } from "../api/platforms.js";

const PLATFORMS = ["all", ...ECOMMERCE_PLATFORMS, ...SOCIAL_PLATFORMS];
const PAGE_SIZE = 20;

const CURRENCY_SYMBOLS = { USD: "$", INR: "₹", EUR: "€", GBP: "£", JPY: "¥" };

function money(n, currency) {
  if (n == null) return "—";
  const symbol = CURRENCY_SYMBOLS[currency] ?? (currency ? `${currency} ` : "$");
  return `${symbol}${Number(n).toLocaleString()}`;
}

export default function DataExplorer() {
  const [query, setQuery] = useState("");
  const [platform, setPlatform] = useState("all");
  const [skip, setSkip] = useState(0);
  const [data, setData] = useState({ records: [], total: 0 });
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    listRecords({ platform, q: query || undefined, limit: PAGE_SIZE, skip })
      .then((res) => {
        if (!cancelled) setData(res);
      })
      .catch((err) => {
        if (!cancelled) setError(err.message);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [platform, query, skip]);

  const rows = data.records || [];
  const total = data.total || 0;

  return (
    <div>
      <PageHeader title="Data Explorer" breadcrumb="Workspace / Data Explorer" />

      <Card title="Collected records" subtitle="Browse, search and filter extracted product data">
        <div className="flex gap-2.5 mb-3">
          <input
            type="text"
            placeholder="Search product name…"
            value={query}
            onChange={(e) => {
              setSkip(0);
              setQuery(e.target.value);
            }}
            className="flex-1 rounded-lg border border-violet/25 bg-white px-3 py-1.5 text-sm focus:outline-none focus:ring-2 focus:ring-violet/40"
          />
          <select
            value={platform}
            onChange={(e) => {
              setSkip(0);
              setPlatform(e.target.value);
            }}
            className="rounded-lg border border-violet/25 bg-white px-3 py-1.5 text-sm capitalize focus:outline-none focus:ring-2 focus:ring-violet/40"
          >
            {PLATFORMS.map((p) => (
              <option key={p} value={p} className="capitalize">
                {p === "all" ? "All platforms" : p}
              </option>
            ))}
          </select>
        </div>

        {error && <p className="text-sm text-coral mb-3">Could not load records: {error}</p>}
        {loading ? (
          <LoadingSpinner label="Loading records…" />
        ) : (
          <DataTable
            keyField="id"
            emptyMessage="No records yet. Records appear here once a job that writes to MongoDB (the default for jobs started from New Extraction) finishes."
            columns={[
              { key: "product", label: "Product" },
              { key: "platform", label: "Platform", render: (r) => <span className="capitalize">{r.platform || "—"}</span> },
              { key: "seller", label: "Seller" },
              { key: "price", label: "Price", render: (r) => money(r.price, r.currency) },
              { key: "mrp", label: "MRP", render: (r) => money(r.mrp, r.currency) },
              { key: "discount_percentage", label: "Discount", render: (r) => (r.discount_percentage != null ? `${r.discount_percentage}%` : "—") },
              { key: "variants", label: "Variants" },
              { key: "reviews", label: "Reviews" },
              { key: "date", label: "Collected" },
            ]}
            rows={rows}
          />
        )}

        {!loading && total > PAGE_SIZE && (
          <div className="flex items-center justify-between mt-3">
            <p className="text-xs text-plum/50">
              {skip + 1}–{Math.min(skip + PAGE_SIZE, total)} of {total}
            </p>
            <div className="flex gap-2">
              <Button variant="secondary" disabled={skip === 0} onClick={() => setSkip(Math.max(0, skip - PAGE_SIZE))}>
                Previous
              </Button>
              <Button variant="secondary" disabled={skip + PAGE_SIZE >= total} onClick={() => setSkip(skip + PAGE_SIZE)}>
                Next
              </Button>
            </div>
          </div>
        )}
      </Card>
    </div>
  );
}
