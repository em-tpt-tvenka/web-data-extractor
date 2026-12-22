export default function PageHeader({ title, breadcrumb, actions }) {
  return (
    <div className="sticky top-0 z-10 bg-lilac flex items-start justify-between mb-4 pb-2">
      <div>
        <h2 className="text-2xl font-bold text-plum">{title}</h2>
        {breadcrumb && <p className="text-xs text-plum/50 mt-0.5">{breadcrumb}</p>}
      </div>
      {actions}
    </div>
  );
}
