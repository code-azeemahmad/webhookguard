import { type ComponentProps, useId } from "react";

type Props = ComponentProps<"select"> & {
  label: string;
  hint?: string;
  options: Readonly<Record<string, string>>;
};

/** A choice from a fixed list: value to text. */
export function Select({ label, hint, options, className = "", ...props }: Props) {
  const id = useId();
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
      <select
        id={id}
        aria-describedby={hint ? `${id}-hint` : undefined}
        className="mt-1.5 block min-h-10 w-full rounded border border-line bg-paper px-3"
        {...props}
      >
        {Object.entries(options).map(([value, text]) => (
          <option key={value} value={value}>
            {text}
          </option>
        ))}
      </select>
    </div>
  );
}
