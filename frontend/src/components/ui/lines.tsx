import { type ComponentProps, useId } from "react";

type Props = ComponentProps<"textarea"> & { label: string; hint?: string; error?: string };

/** Like Field, for a list with one entry on each line. */
export function Lines({ label, hint, error, ...props }: Props) {
  const id = useId();
  const described = [hint && `${id}-hint`, error && `${id}-error`].filter(Boolean).join(" ");
  return (
    <div>
      <label htmlFor={id} className="block text-sm font-medium">
        {label}
      </label>
      {hint && (
        <p id={`${id}-hint`} className="mt-0.5 text-sm text-muted">
          {hint}
        </p>
      )}
      <textarea
        id={id}
        rows={3}
        spellCheck={false}
        aria-invalid={error ? true : undefined}
        aria-describedby={described || undefined}
        className="mt-1.5 block w-full rounded border border-line bg-paper px-3 py-2 aria-invalid:border-dead"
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
