export default function Card({ title, subtitle, actions, children, className = "" }) {
  return (
    <div className={`bg-ivory rounded-2xl border border-violet/15 p-5 ${className}`}>
      {(title || actions) && (
        <div className="flex items-start justify-between mb-3">
          <div>
            {title && <h3 className="text-base font-semibold text-plum">{title}</h3>}
            {subtitle && <p className="text-xs text-plum/60 mt-0.5">{subtitle}</p>}
          </div>
          {actions}
        </div>
      )}
      {children}
    </div>
  );
}
