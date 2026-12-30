export default function Card({ title, subtitle, actions, children, className = "" }) {
  return (
    <section className={`bg-white rounded-2xl border border-violet/20 shadow-card p-5 ${className}`}>
      {(title || actions) && (
        <div className="flex flex-wrap items-start justify-between gap-3 mb-4">
          <div className="min-w-0">
            {title && <h3 className="text-base font-semibold text-plum">{title}</h3>}
            {subtitle && <p className="text-xs text-muted mt-0.5 max-w-3xl leading-relaxed">{subtitle}</p>}
          </div>
          {actions}
        </div>
      )}
      {children}
    </section>
  );
}
