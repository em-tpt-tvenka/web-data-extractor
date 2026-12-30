import { useEffect, useRef } from "react";

// Open dialogs, topmost last: Esc and Tab only act on the topmost one.
const stack = [];
const FOCUSABLE =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), summary, [tabindex]:not([tabindex="-1"])';

/** Keyboard behaviour for a modal or drawer: Esc closes it, Tab stays inside
 * it, and focus returns to where it was on close. Put the returned ref on the
 * panel (with tabIndex={-1}); an element marked data-autofocus gets the
 * initial focus. `busy` blocks Esc. */
export function useDialog(open, onClose, busy = false) {
  const panelRef = useRef(null);
  const latest = useRef({ onClose, busy });
  latest.current = { onClose, busy };

  useEffect(() => {
    if (!open) return undefined;
    const token = {};
    const previous = document.activeElement;
    stack.push(token);
    const panel = panelRef.current;
    (panel?.querySelector("[data-autofocus]") || panel)?.focus();

    function onKey(e) {
      if (stack[stack.length - 1] !== token) return;
      if (e.key === "Escape") {
        // Stops a dialog underneath (now topmost) from also handling this Esc.
        e.stopImmediatePropagation();
        if (!latest.current.busy) latest.current.onClose();
      } else if (e.key === "Tab" && panelRef.current) {
        const items = [...panelRef.current.querySelectorAll(FOCUSABLE)];
        if (!items.length) return;
        const first = items[0];
        const last = items[items.length - 1];
        const active = document.activeElement;
        const outside = !panelRef.current.contains(active) || active === panelRef.current;
        if (e.shiftKey ? active === first || outside : active === last || outside) {
          e.preventDefault();
          (e.shiftKey ? last : first).focus();
        }
      }
    }
    window.addEventListener("keydown", onKey);
    return () => {
      stack.splice(stack.indexOf(token), 1);
      window.removeEventListener("keydown", onKey);
      previous?.focus?.();
    };
  }, [open]);

  return panelRef;
}
