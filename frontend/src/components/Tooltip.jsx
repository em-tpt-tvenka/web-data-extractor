import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";

const GAP = 8;
const MAX_WIDTH = 340;
const EDGE_PADDING = 12;

const LABEL_STYLES = {
  error: "bg-red-400/25 text-red-50",
  warning: "bg-amber-400/25 text-amber-50",
  default: "bg-white/15 text-ivory/90",
};

function normalize(content) {
  if (!content) return [];
  const toItem = (entry) => (typeof entry === "string" ? { text: entry } : entry);
  if (Array.isArray(content)) return content.filter(Boolean).map(toItem);
  if (typeof content === "string") return content.split("\n").filter(Boolean).map(toItem);
  return [];
}

/**
 * Styled hover tooltip, used in place of the native `title` attribute
 * wherever a short label/badge/chip hides a longer explanation.
 *
 * `content` accepts a plain string (split on "\n"), an array of strings,
 * or an array of `{ label, text }` entries — each rendered as its own
 * row with a small uppercase tag, instead of one run-on paragraph.
 *
 * Renders through a portal so it floats above any ancestor with
 * overflow/scroll clipping (scrollable tables, truncated cells, etc.)
 * instead of being cut off inside them.
 */
export default function Tooltip({ content, children, className = "" }) {
  const items = normalize(content);

  const triggerRef = useRef(null);
  const [placement, setPlacement] = useState(null);

  function show() {
    const rect = triggerRef.current?.getBoundingClientRect();
    if (!rect) return;
    const flip = rect.top < 120; // not enough room above -> show below instead
    let left = rect.left + rect.width / 2;
    left = Math.min(
      Math.max(left, EDGE_PADDING + MAX_WIDTH / 2),
      window.innerWidth - EDGE_PADDING - MAX_WIDTH / 2
    );
    setPlacement({
      top: flip ? rect.bottom + GAP : rect.top - GAP,
      left,
      flip,
    });
  }

  function hide() {
    setPlacement(null);
  }

  useEffect(() => {
    if (!placement) return;
    window.addEventListener("scroll", hide, true);
    window.addEventListener("resize", hide);
    return () => {
      window.removeEventListener("scroll", hide, true);
      window.removeEventListener("resize", hide);
    };
  }, [placement]);

  if (!items.length) return children;

  return (
    <span
      ref={triggerRef}
      className={`relative inline ${className}`}
      onMouseEnter={show}
      onMouseLeave={hide}
      onFocus={show}
      onBlur={hide}
    >
      {children}
      {placement &&
        createPortal(
          <span
            role="tooltip"
            className="pointer-events-none fixed z-[1000]"
            style={{
              top: placement.top,
              left: placement.left,
              maxWidth: MAX_WIDTH,
              transform: placement.flip ? "translate(-50%, 0)" : "translate(-50%, -100%)",
            }}
          >
            <span className="relative flex flex-col gap-2.5 rounded-xl bg-plum px-4 py-3 text-left shadow-xl shadow-plum/30 ring-1 ring-black/5">
              {items.map((item, i) => (
                <span key={i} className="flex items-start gap-2.5">
                  {item.label && (
                    <span
                      className={`mt-0.5 shrink-0 rounded px-1.5 py-0.5 text-[10px] font-bold uppercase tracking-wider ${
                        LABEL_STYLES[item.label] || LABEL_STYLES.default
                      }`}
                    >
                      {item.label}
                    </span>
                  )}
                  <span className="text-xs font-medium leading-relaxed text-ivory">{item.text}</span>
                </span>
              ))}
              <span
                className={`absolute left-1/2 h-2 w-2 -translate-x-1/2 rotate-45 bg-plum ${
                  placement.flip ? "-top-1" : "-bottom-1"
                }`}
              />
            </span>
          </span>,
          document.body
        )}
    </span>
  );
}
