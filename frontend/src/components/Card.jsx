export default function Card({ title, subtitle, actions, children, className = "" }) {
  return (
    <div className={`bg-ivory rounded-2xl border border-violet/15 p-6 ${className}`}>
      {(title || actions) && (
        <div className="flex items-start justify-between mb-4">
          <div>
            {title && <h3 className="text-lg font-semibold text-plum">{title}</h3>}
            {subtitle && <p className="text-sm text-plum/60 mt-0.5">{subtitle}</p>}
          </div>
          {actions}
        </div>
      )}
      {children}
    </div>
  );
}
