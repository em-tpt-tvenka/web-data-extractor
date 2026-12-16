export default function PageHeader({ title, breadcrumb, actions }) {
  return (
    <div className="flex items-start justify-between mb-6">
      <div>
        <h2 className="text-3xl font-bold text-plum">{title}</h2>
        {breadcrumb && <p className="text-sm text-plum/50 mt-1">{breadcrumb}</p>}
      </div>
      {actions}
    </div>
  );
}
