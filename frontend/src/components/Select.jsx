import { Children, useEffect, useId, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { ChevronDownIcon } from "./icons.jsx";
import { CONTROL } from "./inputs.jsx";

const GAP = 4;
const EDGE = 12;
const MAX_HEIGHT = 288;

const SIZES = {
  md: { control: "h-10 pl-3 pr-2.5 gap-2 text-sm", option: "py-2 text-sm" },
  sm: { control: "h-8 sm:h-7 pl-2 pr-1.5 gap-1 text-xs", option: "py-1.5 text-xs" },
};

const textOf = (children) => Children.toArray(children).join("");

/** <option> and <optgroup> children -> flat [{ value, label, disabled, group }]. */
function readOptions(children, group) {
  return Children.toArray(children).flatMap(({ type, props }) => (
    type === "optgroup"
      ? readOptions(props.children, props.label)
      : [{ value: String(props.value), label: textOf(props.children), disabled: Boolean(props.disabled), group }]
  ));
}

/** The list goes below the control, or above it when there is more room. */
function placeList(control) {
  const rect = control.getBoundingClientRect();
  const { clientWidth, clientHeight } = document.documentElement;
  const below = clientHeight - rect.bottom - GAP - EDGE;
  const above = rect.top - GAP - EDGE;
  const up = below < Math.min(MAX_HEIGHT, 200) && above > below;
  // Lined up with the nearer side of the window, so a wide list stays inside it.
  const alignRight = rect.left + rect.width / 2 > clientWidth / 2;
  return {
    ...(up ? { bottom: clientHeight - rect.top + GAP } : { top: rect.bottom + GAP }),
    ...(alignRight ? { right: clientWidth - rect.right } : { left: rect.left }),
    minWidth: rect.width,
    maxWidth: clientWidth - 2 * EDGE,
    maxHeight: Math.min(MAX_HEIGHT, up ? above : below),
  };
}

/** The app's dropdown. Used like a native <select>: `value`, `onChange(e)`
 * with `e.target.value` (always a string), and <option>/<optgroup> children.
 * A disabled option is only the placeholder text, never listed.
 * Focus stays on the control; the keyboard works like in a native one. */
export default function Select({ value, onChange, children, size = "md", className = "w-full", disabled, ...props }) {
  const listId = useId();
  const controlRef = useRef(null);
  const listRef = useRef(null);
  const typed = useRef({ text: "", at: 0 });
  const [place, setPlace] = useState(null); // where the list is; null = closed
  const [active, setActive] = useState(0);

  const all = readOptions(children);
  const options = all.filter((o) => !o.disabled);
  const current = String(value ?? "");
  const selected = all.find((o) => o.value === current);
  const open = Boolean(place) && !disabled;
  const styles = SIZES[size];

  const close = () => setPlace(null);

  function show(index = options.findIndex((o) => o.value === current)) {
    setActive(Math.max(0, index));
    setPlace(placeList(controlRef.current));
  }

  function choose(option) {
    close();
    if (option && option.value !== current) onChange?.({ target: { value: option.value } });
  }

  /** Typing letters jumps to the next option that starts with them. */
  function jumpTo(key) {
    const now = Date.now();
    const text = (now - typed.current.at < 700 ? typed.current.text : "") + key.toLowerCase();
    typed.current = { text, at: now };
    const from = open ? active : options.findIndex((o) => o.value === current);
    // One letter moves on to the next match; more letters refine this one.
    const start = text.length === 1 ? from + 1 : Math.max(0, from);
    const order = options.map((_, i) => (start + i) % options.length);
    const match = order.find((i) => options[i].label.toLowerCase().startsWith(text));
    if (match === undefined) return;
    if (open) setActive(match);
    else show(match);
  }

  function handleKeyDown(e) {
    if (e.ctrlKey || e.metaKey) return;
    const last = options.length - 1;
    const typing = Date.now() - typed.current.at < 700;
    if (e.key.length === 1 && (e.key !== " " || typing)) {
      e.preventDefault();
      e.stopPropagation(); // not a page shortcut
      jumpTo(e.key);
    } else if (!open) {
      if (!["ArrowDown", "ArrowUp", "Enter", " "].includes(e.key)) return;
      e.preventDefault();
      show();
    } else if (e.key === "Tab") {
      choose(options[active]);
    } else {
      const move = { ArrowDown: Math.min(last, active + 1), ArrowUp: Math.max(0, active - 1), Home: 0, End: last };
      if (e.key in move) setActive(move[e.key]);
      else if (e.key === "Enter" || e.key === " ") choose(options[active]);
      else if (e.key === "Escape") close();
      else return;
      e.preventDefault();
      e.stopPropagation(); // Escape closes the list, not the dialog around it
    }
  }

  useEffect(() => {
    if (!open) return undefined;
    // The list does not follow the control, so it closes when the page moves.
    const onScroll = (e) => {
      if (!listRef.current?.contains(e.target)) close();
    };
    window.addEventListener("scroll", onScroll, true);
    window.addEventListener("resize", close);
    return () => {
      window.removeEventListener("scroll", onScroll, true);
      window.removeEventListener("resize", close);
    };
  }, [open]);

  useEffect(() => {
    if (open) document.getElementById(`${listId}-${active}`)?.scrollIntoView({ block: "nearest" });
  }, [open, active, listId]);

  return (
    <>
      <button
        {...props}
        ref={controlRef}
        type="button"
        role="combobox"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={open ? listId : undefined}
        aria-activedescendant={open ? `${listId}-${active}` : undefined}
        disabled={disabled}
        onClick={() => (open ? close() : show())}
        onKeyDown={handleKeyDown}
        onBlur={close}
        className={`${CONTROL} inline-flex items-center justify-between text-left ${styles.control} ${
          open ? "border-violet-500 ring-2 ring-violet/40" : ""
        } ${className}`}
      >
        {/* Every label takes part in the width, so it does not change with the selection. */}
        <span className="grid min-w-0">
          {all.map((o) => (
            <span key={o.value} aria-hidden="true" className="invisible col-start-1 row-start-1 h-0 truncate">{o.label}</span>
          ))}
          <span className={`col-start-1 row-start-1 truncate ${selected?.disabled ? "text-muted" : ""}`}>
            {selected?.label || "\u00a0"}
          </span>
        </span>
        <ChevronDownIcon
          width={size === "sm" ? 14 : 16}
          height={size === "sm" ? 14 : 16}
          aria-hidden="true"
          className={`shrink-0 text-violet-600 transition-transform ${open ? "rotate-180" : ""}`}
        />
      </button>
      {open && createPortal(
        <div
          ref={listRef}
          id={listId}
          role="listbox"
          style={place}
          onMouseDown={(e) => e.preventDefault()} // keeps the focus on the control
          className="fixed z-[960] overflow-y-auto rounded-xl border border-violet/30 bg-white p-1 shadow-xl shadow-plum/20 animate-[fadeIn_.12s_ease-out]"
        >
          {options.map((o, i) => {
            const isSelected = o.value === current;
            const startsGroup = o.group && o.group !== options[i - 1]?.group;
            return (
              <div key={o.value} role="presentation">
                {startsGroup && (
                  <p role="presentation" className="px-3 pt-2.5 pb-1 text-[11px] font-semibold uppercase tracking-wider text-muted">
                    {o.group}
                  </p>
                )}
                <div
                  id={`${listId}-${i}`}
                  role="option"
                  aria-selected={isSelected}
                  onMouseMove={() => i !== active && setActive(i)}
                  onClick={() => choose(o)}
                  className={`flex items-center justify-between gap-3 rounded-lg px-3 cursor-pointer ${styles.option} ${
                    isSelected ? "font-semibold text-violet-700" : "text-plum"
                  } ${i === active ? "bg-lavender/70" : isSelected ? "bg-violet-50" : ""}`}
                >
                  <span className="truncate">{o.label}</span>
                  <span aria-hidden="true" className={isSelected ? "text-violet-600" : "invisible"}>✓</span>
                </div>
              </div>
            );
          })}
        </div>,
        document.body,
      )}
    </>
  );
}
