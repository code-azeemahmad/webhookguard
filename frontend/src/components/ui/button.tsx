import type { ComponentProps } from "react";

const VARIANTS = {
  primary: "bg-action text-paper hover:bg-action-strong",
  secondary: "border border-line bg-paper text-ink hover:bg-wash",
  danger: "bg-dead text-paper hover:brightness-90",
} as const;

export type ButtonVariant = keyof typeof VARIANTS;

/** The look alone, for links that act as buttons. */
export function buttonStyle(variant: ButtonVariant = "primary"): string {
  return `inline-flex min-h-10 items-center justify-center rounded px-4 text-sm font-medium disabled:opacity-60 aria-disabled:opacity-60 ${VARIANTS[variant]}`;
}

type Props = ComponentProps<"button"> & { variant?: ButtonVariant; pending?: boolean };

export function Button({
  variant = "primary",
  pending = false,
  type = "button",
  disabled,
  className = "",
  onClick,
  ...props
}: Props) {
  return (
    <button
      type={type}
      disabled={disabled}
      // Not `disabled`: that would take the focus away from someone using the keyboard.
      aria-disabled={pending || undefined}
      aria-busy={pending || undefined}
      onClick={(event) => (pending ? event.preventDefault() : onClick?.(event))}
      className={`${buttonStyle(variant)} ${className}`}
      {...props}
    />
  );
}
