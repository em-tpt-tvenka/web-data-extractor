const VARIANTS = {
  primary: "bg-violet text-white hover:bg-violet/90",
  secondary: "bg-ivory border border-violet/30 text-plum hover:bg-lavender/40",
  danger: "bg-coral/15 text-coral hover:bg-coral/25",
  ghost: "text-plum/70 hover:bg-plum/5",
};

const SIZES = {
  md: "gap-1.5 px-3.5 py-1.5 rounded-lg text-sm",
  // For tight spots like a table's action column, where several buttons
  // sit side by side -- same shape language, less footprint.
  sm: "gap-1.5 px-3 py-1.5 rounded-lg text-xs",
};

export default function Button({ variant = "primary", size = "md", className = "", disabled, children, ...props }) {
  return (
    <button
      disabled={disabled}
      className={`inline-flex items-center justify-center font-semibold whitespace-nowrap transition-colors disabled:opacity-50 disabled:cursor-not-allowed ${SIZES[size]} ${VARIANTS[variant]} ${className}`}
      {...props}
    >
      {children}
    </button>
  );
}
