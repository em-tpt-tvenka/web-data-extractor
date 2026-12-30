import { LayersIcon } from "./icons.jsx";

export default function EmptyState({ message, title, action, icon: Icon = LayersIcon }) {
  return (
    <div className="flex flex-col items-center justify-center text-center py-10 px-4">
      <span className="flex items-center justify-center w-11 h-11 rounded-full bg-violet-50 text-violet-600 mb-3">
        <Icon aria-hidden="true" />
      </span>
      {title && <p className="text-sm font-semibold text-plum">{title}</p>}
      <p className="text-sm text-muted max-w-md">{message}</p>
      {action && <div className="mt-4">{action}</div>}
    </div>
  );
}
