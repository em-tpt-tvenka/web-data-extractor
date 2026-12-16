/** Marks a card/section/row as illustrative, not backed by a live API --
 * reused everywhere instead of silently presenting placeholder data as real. */
export default function DemoBadge({ label = "Demo data" }) {
  return (
    <span className="text-[10px] font-semibold tracking-wide uppercase px-2 py-0.5 rounded-full bg-coral/15 text-coral">
      {label}
    </span>
  );
}
