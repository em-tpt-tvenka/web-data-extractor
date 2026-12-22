/** Renders one ConfigField (from a platform's GET /config-schema response)
 * as the right input control -- the New Extraction form has no per-platform
 * hardcoded fields, it's driven entirely by this schema. */
export default function FormField({ field, value, onChange }) {
  const { name, label, type, description, options, validation } = field;
  const inputId = `field-${name}`;

  const wrapper = (control) => (
    <div className="mb-3">
      <label htmlFor={inputId} className="block text-sm font-medium text-plum mb-1">
        {label}
        {validation?.required && <span className="text-coral"> *</span>}
      </label>
      {control}
      {description && <p className="text-xs text-plum/50 mt-1">{description}</p>}
    </div>
  );

  if (type === "boolean") {
    return (
      <label className="flex items-center gap-2 mb-3 cursor-pointer">
        <input
          id={inputId}
          type="checkbox"
          checked={!!value}
          onChange={(e) => onChange(e.target.checked)}
          className="w-4 h-4 accent-violet"
        />
        <span className="text-sm font-medium text-plum">{label}</span>
        {description && <span className="text-xs text-plum/50">— {description}</span>}
      </label>
    );
  }

  if (type === "enum") {
    return wrapper(
      <select
        id={inputId}
        value={value ?? ""}
        onChange={(e) => onChange(e.target.value)}
        className="w-full rounded-lg border border-violet/25 bg-white px-3 py-1.5 text-sm text-plum focus:outline-none focus:ring-2 focus:ring-violet/40"
      >
        <option value="" disabled>
          Select…
        </option>
        {options?.map((opt) => (
          <option key={opt.value} value={opt.value}>
            {opt.label}
          </option>
        ))}
      </select>
    );
  }

  if (type === "integer" || type === "decimal") {
    return wrapper(
      <input
        id={inputId}
        type="number"
        value={value ?? ""}
        min={validation?.minimum ?? undefined}
        max={validation?.maximum ?? undefined}
        step={type === "decimal" ? "any" : 1}
        onChange={(e) => onChange(e.target.value === "" ? null : Number(e.target.value))}
        className="w-full rounded-lg border border-violet/25 bg-white px-3 py-1.5 text-sm text-plum focus:outline-none focus:ring-2 focus:ring-violet/40"
      />
    );
  }

  if (type === "array") {
    return wrapper(
      <input
        id={inputId}
        type="text"
        value={Array.isArray(value) ? value.join(", ") : value ?? ""}
        placeholder="Comma-separated values"
        onChange={(e) =>
          onChange(
            e.target.value
              .split(",")
              .map((s) => s.trim())
              .filter(Boolean)
          )
        }
        className="w-full rounded-lg border border-violet/25 bg-white px-3 py-1.5 text-sm text-plum focus:outline-none focus:ring-2 focus:ring-violet/40"
      />
    );
  }

  // string (default)
  return wrapper(
    <input
      id={inputId}
      type="text"
      value={value ?? ""}
      maxLength={validation?.max_length ?? undefined}
      onChange={(e) => onChange(e.target.value)}
      className="w-full rounded-lg border border-violet/25 bg-white px-3 py-1.5 text-sm text-plum focus:outline-none focus:ring-2 focus:ring-violet/40"
    />
  );
}
