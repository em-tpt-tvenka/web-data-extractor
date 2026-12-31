import { useEffect, useState } from "react";
import { Field, TextInput } from "./inputs.jsx";
import Select from "./Select.jsx";

const toList = (text) => text.split(",").map((s) => s.trim()).filter(Boolean);
const toText = (value) => (Array.isArray(value) ? value.join(", ") : value ?? "");

/** Comma-separated text <-> array. Keeps the text exactly as typed: rebuilding
 * it from the parsed array on each keystroke would drop a just-typed comma or
 * space, so a second value could never be entered. */
function ListInput({ id, value, onChange }) {
  const [text, setText] = useState(() => toText(value));

  // Follow a value set from outside (e.g. another platform's defaults).
  useEffect(() => {
    setText((prev) => (toList(prev).join() === toList(toText(value)).join() ? prev : toText(value)));
  }, [value]);

  return (
    <TextInput
      id={id}
      value={text}
      placeholder="Comma-separated values"
      onChange={(e) => {
        setText(e.target.value);
        onChange(toList(e.target.value));
      }}
    />
  );
}

/** Renders one ConfigField (from a platform's GET /config-schema response)
 * as the right input control -- the New Extraction form has no per-platform
 * hardcoded fields, it's driven entirely by this schema. */
export default function FormField({ field, value, onChange }) {
  const { name, label, type, description, options, validation } = field;
  const id = `field-${name}`;

  if (type === "boolean") {
    return (
      <label
        className={`flex items-start gap-3 mb-4 p-3 rounded-xl border cursor-pointer transition-colors ${
          value ? "border-violet-500/60 bg-violet-50" : "border-violet/25 hover:border-violet-500"
        }`}
      >
        <input
          id={id}
          type="checkbox"
          checked={!!value}
          onChange={(e) => onChange(e.target.checked)}
          className="w-4 h-4 mt-0.5 accent-violet-600 shrink-0"
        />
        <span>
          <span className="block text-sm font-medium text-plum">{label}</span>
          {description && <span className="block text-xs text-muted mt-0.5">{description}</span>}
        </span>
      </label>
    );
  }

  let control;
  if (type === "enum") {
    control = (
      <Select id={id} value={value ?? ""} onChange={(e) => onChange(e.target.value)}>
        <option value="" disabled>Select…</option>
        {options?.map((opt) => <option key={opt.value} value={opt.value}>{opt.label}</option>)}
      </Select>
    );
  } else if (type === "integer" || type === "decimal") {
    control = (
      <TextInput
        id={id}
        type="number"
        value={value ?? ""}
        min={validation?.minimum ?? undefined}
        max={validation?.maximum ?? undefined}
        step={type === "decimal" ? "any" : 1}
        onChange={(e) => onChange(e.target.value === "" ? null : Number(e.target.value))}
      />
    );
  } else if (type === "array") {
    control = <ListInput id={id} value={value} onChange={onChange} />;
  } else {
    control = (
      <TextInput
        id={id}
        value={value ?? ""}
        maxLength={validation?.max_length ?? undefined}
        onChange={(e) => onChange(e.target.value)}
      />
    );
  }

  return (
    <Field label={label} htmlFor={id} required={validation?.required} hint={description}>
      {control}
    </Field>
  );
}
