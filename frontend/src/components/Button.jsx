const VARIANTS = {
  primary: "bg-violet-600 text-white hover:bg-violet-700 shadow-sm",
  secondary: "bg-white border border-violet/40 text-plum hover:bg-violet-50 hover:border-violet-500",
  danger: "bg-coral/15 text-coral-600 hover:bg-coral/25",
  ghost: "text-violet-600 hover:bg-violet-50",
};

const SIZES = {
  md: "gap-1.5 px-3.5 h-9 rounded-lg text-sm",
  // For tight spots like a table's action column, where several buttons
  // sit side by side -- same shape language, less footprint.
  sm: "gap-1.5 px-2.5 h-8 rounded-lg text-xs",
};

/** The one button style of the app. With `href` it renders a link that looks
 * the same (e.g. file downloads), never a <button> nested in an <a>. */
export default function Button({
  variant = "primary", size = "md", className = "", type = "button", href, children, ...props
}) {
  const cls =
    "inline-flex items-center justify-center font-semibold whitespace-nowrap transition-colors " +
    "focus:outline-none focus-visible:ring-2 focus-visible:ring-violet-500 focus-visible:ring-offset-1 " +
    `disabled:opacity-50 disabled:cursor-not-allowed ${SIZES[size]} ${VARIANTS[variant]} ${className}`;
  if (href) return <a href={href} className={cls} {...props}>{children}</a>;
  return <button type={type} className={cls} {...props}>{children}</button>;
}
