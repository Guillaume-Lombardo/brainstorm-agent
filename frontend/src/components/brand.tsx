import { cn } from "@/lib/utils";

/**
 * The application mark: the three narrowing lines of `app/icon.svg`, from a broad pitch to a
 * thin delivery slice, on the primary color.
 *
 * Args:
 *   className (string | undefined): Size and spacing classes.
 *
 * Returns:
 *   JSX.Element: The decorative mark, hidden from assistive technologies.
 */
export function BrandMark({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 32 32" aria-hidden className={cn("size-6 shrink-0", className)}>
      <rect width="32" height="32" rx="8" className="fill-primary" />
      <path
        d="M8 10h16M8 16h11M8 22h6"
        className="stroke-primary-foreground"
        strokeWidth="3"
        strokeLinecap="round"
      />
    </svg>
  );
}

/**
 * The mark followed by the application name.
 *
 * Args:
 *   name (string): Application name.
 *   className (string | undefined): Layout and type classes.
 *
 * Returns:
 *   JSX.Element: The brand lockup.
 */
export function Brand({ name, className }: { name: string; className?: string }) {
  return (
    <span className={cn("flex items-center gap-2 font-bold tracking-tight", className)}>
      <BrandMark />
      {name}
    </span>
  );
}
