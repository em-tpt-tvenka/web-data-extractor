import { platformLabel } from "../lib/labels.js";

export default function PlatformTag({ platform }) {
  return (
    <span className="inline-block text-xs font-medium px-2.5 py-1 rounded-md bg-lavender/70 text-plum whitespace-nowrap">
      {platformLabel(platform)}
    </span>
  );
}
