import { forwardRef } from "react";
import { SearchIcon } from "./icons.jsx";

const CONTROL =
  "rounded-lg border border-violet/40 bg-white text-sm text-plum placeholder:text-muted/80 transition-colors " +
  "hover:border-violet-500 focus:outline-none focus:border-violet-500 focus:ring-2 focus:ring-violet/40 " +
  "disabled:bg-lilac disabled:text-muted disabled:border-violet/20 disabled:cursor-not-allowed";

/** Label + control + hint. Every form field in the app goes through this. */
export function Field({ label, htmlFor, required, hint, className = "", children }) {
  return (
    <div className={`mb-4 ${className}`}>
      <label htmlFor={htmlFor} className="block text-sm font-medium text-plum mb-1.5">
        {label}
        {required && <span className="text-coral-600"> *</span>}
      </label>
      {children}
      {hint && <p className="text-xs text-muted mt-1">{hint}</p>}
    </div>
  );
}

export const TextInput = forwardRef(function TextInput({ className = "", type = "text", ...props }, ref) {
  return <input ref={ref} type={type} className={`${CONTROL} w-full h-10 px-3 ${className}`} {...props} />;
});

export function TextArea({ className = "", ...props }) {
  return <textarea className={`${CONTROL} w-full px-3 py-2 min-h-[72px] ${className}`} {...props} />;
}

export function Select({ className = "w-full", children, ...props }) {
  return <select className={`${CONTROL} h-10 px-3 ${className}`} {...props}>{children}</select>;
}

/** Search box with an icon and a clear button. `shortcut` shows a key hint
 * while it is empty. */
export const SearchInput = forwardRef(function SearchInput(
  { value, onChange, label = "Search", placeholder, shortcut, className = "" }, ref,
) {
  return (
    <div className={`relative ${className}`}>
      <SearchIcon className="w-4 h-4 text-muted absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" />
      <TextInput
        ref={ref}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        placeholder={placeholder}
        aria-label={label}
        className="pl-9 pr-10"
      />
      {value ? (
        <button
          type="button"
          onClick={() => onChange("")}
          aria-label="Clear search"
          className="absolute right-2 top-1/2 -translate-y-1/2 w-7 h-7 rounded-md text-muted hover:bg-plum/5 hover:text-plum"
        >
          ×
        </button>
      ) : shortcut ? (
        <kbd className="absolute right-3 top-1/2 -translate-y-1/2 text-[11px] text-muted border border-violet/30 rounded px-1.5 py-0.5 bg-lilac pointer-events-none">
          {shortcut}
        </kbd>
      ) : null}
    </div>
  );
});

/** Checkboxes shown as selectable chips, e.g. output formats.
 * `options`: [{ value, label }]; `value`: the selected values. */
export function CheckboxChips({ options, value, onChange, label }) {
  return (
    <div role="group" aria-label={label} className="flex flex-wrap gap-2">
      {options.map((o) => {
        const on = value.includes(o.value);
        return (
          <label
            key={o.value}
            className={`flex items-center gap-2 h-10 px-3.5 rounded-lg border text-sm font-medium cursor-pointer transition-colors ${
              on ? "border-violet-500 bg-violet-50 text-plum" : "border-violet/30 text-muted hover:border-violet-500"
            }`}
          >
            <input
              type="checkbox"
              className="w-4 h-4 accent-violet-600"
              checked={on}
              onChange={() => onChange(on ? value.filter((v) => v !== o.value) : [...value, o.value])}
            />
            {o.label}
          </label>
        );
      })}
    </div>
  );
}
