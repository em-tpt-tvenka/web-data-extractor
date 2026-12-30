export default function PageHeader({ title, description, actions, back }) {
  return (
    <div className="flex flex-wrap items-end justify-between gap-3 mb-5">
      <div>
        {back}
        <h2 className="text-2xl font-bold text-plum tracking-tight">{title}</h2>
        {description && <p className="text-sm text-muted mt-1">{description}</p>}
      </div>
      {actions}
    </div>
  );
}
