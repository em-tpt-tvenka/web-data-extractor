const VARIANTS = {
  primary: "bg-violet text-white hover:bg-violet/90",
  secondary: "bg-ivory border border-violet/30 text-plum hover:bg-lavender/40",
  danger: "bg-coral/15 text-coral hover:bg-coral/25",
  ghost: "text-plum/70 hover:bg-plum/5",
};

export default function Button({ variant = "primary", className = "", disabled, children, ...props }) {
  return (
    <button
      disabled={disabled}
      className={`inline-flex items-center justify-center gap-2 px-4 py-2 rounded-xl text-sm font-semibold transition-colors disabled:opacity-50 disabled:cursor-not-allowed ${VARIANTS[variant]} ${className}`}
      {...props}
    >
      {children}
    </button>
  );
}
