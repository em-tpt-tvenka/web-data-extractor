import { createPortal } from "react-dom";
import { useDialog } from "../lib/useDialog.js";

const SIZES = { md: "max-w-xl", lg: "max-w-2xl", xl: "max-w-4xl", full: "max-w-6xl h-[85vh]" };

/** The one modal shell: backdrop, header, scrolling body, footer. Esc or a
 * click outside closes it (not while `busy`). A modal opened from another one
 * stacks on top of it. */
export default function Modal({
  open = true, onClose, title, subtitle, size = "lg", busy = false, headerActions, footer,
  bodyClassName = "overflow-y-auto px-5 py-4", children,
}) {
  const panelRef = useDialog(open, onClose, busy);
  if (!open) return null;
  return createPortal(
    <div
      className="fixed inset-0 z-[950] flex items-center justify-center bg-plum/40 p-4 animate-[fadeIn_.12s_ease-out]"
      onMouseDown={(e) => e.target === e.currentTarget && !busy && onClose()}
    >
      <div
        ref={panelRef}
        tabIndex={-1}
        role="dialog"
        aria-modal="true"
        aria-label={title}
        className={`w-full ${SIZES[size]} max-h-[88vh] flex flex-col rounded-2xl bg-white shadow-2xl shadow-plum/30 focus:outline-none`}
      >
        <header className="flex items-start gap-3 px-5 pt-4 pb-3 border-b border-violet/15">
          <div className="min-w-0 flex-1">
            <h3 className="text-base font-semibold text-plum break-words">{title}</h3>
            {subtitle && <p className="text-xs text-muted mt-0.5 break-words">{subtitle}</p>}
          </div>
          {headerActions}
          <CloseButton onClick={onClose} disabled={busy} />
        </header>
        <div className={`flex-1 min-h-0 ${bodyClassName}`}>{children}</div>
        {footer && (
          <footer className="flex flex-wrap items-center justify-between gap-3 px-5 py-3 border-t border-violet/15">{footer}</footer>
        )}
      </div>
    </div>,
    document.body,
  );
}

export function CloseButton({ label = "Close", className = "", ...props }) {
  return (
    <button
      type="button"
      aria-label={label}
      className={`shrink-0 w-8 h-8 rounded-lg text-muted hover:bg-plum/5 hover:text-plum text-xl leading-none disabled:opacity-40 focus:outline-none focus-visible:ring-2 focus-visible:ring-violet-500 ${className}`}
      {...props}
    >
      ×
    </button>
  );
}
