import { type ComponentProps, useId } from "react";

type Props = ComponentProps<"input"> & { label: string; hint?: string; error?: string };

/** An input with its label, hint and error, tied together for screen readers. */
export function Field({ label, hint, error, className = "", ...props }: Props) {
  const id = useId();
  const described = [hint && `${id}-hint`, error && `${id}-error`].filter(Boolean).join(" ");
  return (
    <div className={className}>
      <label htmlFor={id} className="block text-sm font-medium">
        {label}
      </label>
      {hint && (
        <p id={`${id}-hint`} className="mt-0.5 text-sm text-muted">
          {hint}
        </p>
      )}
      <input
        id={id}
        aria-invalid={error ? true : undefined}
        aria-describedby={described || undefined}
        className="mt-1.5 block min-h-10 w-full rounded border border-line bg-paper px-3 aria-invalid:border-dead"
        {...props}
      />
      {error && (
        <p id={`${id}-error`} className="mt-1 text-sm text-dead">
          {error}
        </p>
      )}
    </div>
  );
}
