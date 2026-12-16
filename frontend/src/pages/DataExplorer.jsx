import { useMemo, useState } from "react";
import PageHeader from "../components/PageHeader.jsx";
import Card from "../components/Card.jsx";
import DataTable from "../components/DataTable.jsx";
import DemoBadge from "../components/DemoBadge.jsx";

// No records-listing API exists on the backend (confirmed by survey) -- the
// only real record access is per-job file exports (JobStatusResponse.exports
// paths), which the browser can't read directly. This table is sample data
// only, clearly labeled, so the screen is never presented as live.
const SAMPLE_RECORDS = [
  { id: 1, product: "Samsung Galaxy S26", platform: "amazon", seller: "Appario Retail", price: 1199, mrp: 1399, discount: "14%", variants: 4, reviews: 2318, date: "2026-12-10" },
  { id: 2, product: "Lenovo ThinkPad X1", platform: "flipkart", seller: "RP Sales", price: 1649, mrp: 1799, discount: "8%", variants: 2, reviews: 540, date: "2026-12-11" },
  { id: 3, product: "Smart TV 55-inch QLED", platform: "walmart", seller: "Walmart.com", price: 699, mrp: 899, discount: "22%", variants: 3, reviews: 1120, date: "2026-12-12" },
  { id: 4, product: "Galaxy Buds Pro", platform: "bestbuy", seller: "Best Buy", price: 179, mrp: 199, discount: "10%", variants: 5, reviews: 860, date: "2026-12-12" },
  { id: 5, product: "Wireless Mechanical Keyboard", platform: "alibaba", seller: "Shenzhen TechCo", price: 42, mrp: 55, discount: "24%", variants: 6, reviews: 210, date: "2026-12-13" },
];

export default function DataExplorer() {
  const [query, setQuery] = useState("");
  const [platform, setPlatform] = useState("all");

  const filtered = useMemo(() => {
    return SAMPLE_RECORDS.filter((r) => {
      const matchesQuery = !query || r.product.toLowerCase().includes(query.toLowerCase());
      const matchesPlatform = platform === "all" || r.platform === platform;
      return matchesQuery && matchesPlatform;
    });
  }, [query, platform]);

  const platforms = ["all", ...new Set(SAMPLE_RECORDS.map((r) => r.platform))];

  return (
    <div>
      <PageHeader title="Data Explorer" breadcrumb="Workspace / Data Explorer" />

      <Card
        title="Collected records"
        subtitle="A records-listing API doesn't exist on the backend yet — exported files only"
        actions={<DemoBadge label="Sample data" />}
      >
        <div className="flex gap-3 mb-4">
          <input
            type="text"
            placeholder="Search product name…"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            className="flex-1 rounded-lg border border-violet/25 bg-white px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-violet/40"
          />
          <select
            value={platform}
            onChange={(e) => setPlatform(e.target.value)}
            className="rounded-lg border border-violet/25 bg-white px-3 py-2 text-sm capitalize focus:outline-none focus:ring-2 focus:ring-violet/40"
          >
            {platforms.map((p) => (
              <option key={p} value={p} className="capitalize">
                {p === "all" ? "All platforms" : p}
              </option>
            ))}
          </select>
        </div>
        <DataTable
          columns={[
            { key: "product", label: "Product" },
            { key: "platform", label: "Platform", render: (r) => <span className="capitalize">{r.platform}</span> },
            { key: "seller", label: "Seller" },
            { key: "price", label: "Price", render: (r) => `$${r.price}` },
            { key: "mrp", label: "MRP", render: (r) => `$${r.mrp}` },
            { key: "discount", label: "Discount" },
            { key: "variants", label: "Variants" },
            { key: "reviews", label: "Reviews" },
            { key: "date", label: "Extracted" },
          ]}
          rows={filtered}
        />
        <p className="text-xs text-plum/50 mt-3">
          To browse real collected records today, open a completed job's export file
          directly from <code>local_data/exports/&lt;platform&gt;/</code> (path shown
          in Jobs Monitor's job detail).
        </p>
      </Card>
    </div>
  );
}
