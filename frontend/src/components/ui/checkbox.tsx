import type { ComponentProps } from "react";

export function Checkbox({ label, ...props }: ComponentProps<"input"> & { label: string }) {
  return (
    <label className="flex items-start gap-2 text-sm">
      <input type="checkbox" className="mt-0.5 size-4 accent-action" {...props} />
      {label}
    </label>
  );
}
