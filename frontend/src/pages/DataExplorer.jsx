import { useEffect, useState } from "react";
import PageLayout from "../components/PageLayout.jsx";
import Alert from "../components/Alert.jsx";
import Card from "../components/Card.jsx";
import DataTable from "../components/DataTable.jsx";
import DateTime from "../components/DateTime.jsx";
import Pagination from "../components/Pagination.jsx";
import PlatformTag from "../components/PlatformTag.jsx";
import { SearchInput } from "../components/inputs.jsx";
import Select from "../components/Select.jsx";
import { listRecords } from "../api/records.js";
import { ECOMMERCE_PLATFORMS, NEWS_PLATFORMS, SOCIAL_PLATFORMS } from "../api/platforms.js";
import { platformLabel } from "../lib/labels.js";
import { useDebouncedValue } from "../lib/useDebouncedValue.js";

const PLATFORMS = [...ECOMMERCE_PLATFORMS, ...SOCIAL_PLATFORMS, ...NEWS_PLATFORMS];
const CURRENCY_SYMBOLS = { USD: "$", INR: "₹", EUR: "€", GBP: "£", JPY: "¥" };

function money(n, currency) {
  if (n == null) return "—";
  const symbol = CURRENCY_SYMBOLS[currency] ?? (currency ? `${currency} ` : "$");
  return `${symbol}${Number(n).toLocaleString()}`;
}

const COLUMNS = [
  { key: "product", label: "Product", className: "max-w-[280px] font-medium" },
  { key: "platform", label: "Platform", render: (r) => <PlatformTag platform={r.platform} /> },
  { key: "seller", label: "Seller", className: "max-w-[200px]" },
  { key: "price", label: "Price", align: "right", render: (r) => money(r.price, r.currency) },
  { key: "mrp", label: "MRP", align: "right", render: (r) => money(r.mrp, r.currency) },
  {
    key: "discount_percentage", label: "Discount", align: "right",
    render: (r) => (r.discount_percentage != null ? `${r.discount_percentage}%` : "—"),
  },
  { key: "variants", label: "Variants", align: "right" },
  { key: "reviews", label: "Reviews", align: "right", render: (r) => r.reviews?.toLocaleString() ?? "—" },
  { key: "date", label: "Collected", render: (r) => <DateTime value={r.date} /> },
];

export default function DataExplorer() {
  const [query, setQuery] = useState("");
  const [platform, setPlatform] = useState("all");
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(25);
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  // One request when typing pauses, not one per key press.
  const q = useDebouncedValue(query.trim());

  useEffect(() => { setPage(1); }, [q]);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    listRecords({ platform, q: q || undefined, limit: pageSize, skip: (page - 1) * pageSize })
      .then((res) => !cancelled && setData(res))
      .catch((err) => !cancelled && setError(err.message))
      .finally(() => !cancelled && setLoading(false));
    return () => { cancelled = true; };
  }, [platform, q, page, pageSize]);

  const total = data?.total || 0;
  const filtered = q !== "" || platform !== "all";

  return (
    <PageLayout title="Data Explorer" description="Browse, search and filter the records you have collected.">
      <Card fill>
        <div className="flex flex-wrap gap-2 mb-4">
          <SearchInput
            value={query}
            onChange={setQuery}
            label="Search records"
            placeholder="Search by product name or post title"
            className="flex-1 min-w-[220px]"
          />
          <Select
            value={platform}
            onChange={(e) => {
              setPage(1);
              setPlatform(e.target.value);
            }}
            aria-label="Filter by platform"
            className="w-auto"
          >
            <option value="all">All platforms</option>
            {PLATFORMS.map((p) => <option key={p} value={p}>{platformLabel(p)}</option>)}
          </Select>
        </div>

        {error && <Alert tone="error" className="mb-4">Could not load records: {error}</Alert>}
        {(data || !error) && (
          <DataTable
            key={page}
            loading={!data}
            stale={loading && Boolean(data)}
            emptyMessage={
              filtered
                ? "No records match this search."
                : "No records yet. Records appear here once a job started from New Extraction finishes."
            }
            columns={COLUMNS}
            rows={data?.records}
          />
        )}
        {total > 0 && (
          <Pagination
            page={page}
            pageSize={pageSize}
            total={total}
            onPageChange={setPage}
            onPageSizeChange={(n) => {
              setPage(1);
              setPageSize(n);
            }}
          />
        )}
      </Card>
    </PageLayout>
  );
}
