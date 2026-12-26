"use client";

import { type ReactNode, useId, useLayoutEffect, useRef } from "react";

import { ErrorAlert } from "./alert";
import { Button } from "./button";

type Props = {
  title: string;
  children: ReactNode;
  /** Says what happens, such as "Delete endpoint". */
  action: string;
  danger?: boolean;
  pending: boolean;
  error: unknown;
  onConfirm: () => void;
  onCancel: () => void;
};

/**
 * Asks before something that cannot be undone. Render it only while it is open. The browser keeps
 * the focus inside, closes it on Escape and gives the focus back.
 */
export function Confirm(props: Props) {
  const { title, children, action, danger = false, pending, error, onConfirm, onCancel } = props;
  const dialog = useRef<HTMLDialogElement>(null);
  const titleId = useId();

  // A layout effect: it closes the dialog while it is still in the page, so the focus returns.
  useLayoutEffect(() => {
    const element = dialog.current;
    element?.showModal();
    return () => element?.close();
  }, []);

  return (
    <dialog
      ref={dialog}
      aria-labelledby={titleId}
      onCancel={(event) => {
        event.preventDefault();
        if (!pending) onCancel();
      }}
      // Browsers close a dialog on a second Escape, whatever we say to the first.
      onClose={() => {
        if (dialog.current?.open) return;
        if (pending) dialog.current?.showModal();
        else onCancel();
      }}
      className="m-auto w-full max-w-md rounded border border-line bg-paper p-6 text-ink backdrop:bg-ink/50"
    >
      <h2 id={titleId} className="text-lg font-semibold">
        {title}
      </h2>
      <div className="mt-2 space-y-3 text-sm">
        {children}
        <ErrorAlert error={error} />
      </div>
      <div className="mt-6 flex justify-end gap-3">
        <Button variant="secondary" disabled={pending} onClick={onCancel}>
          Cancel
        </Button>
        <Button variant={danger ? "danger" : "primary"} pending={pending} onClick={onConfirm}>
          {action}
        </Button>
      </div>
    </dialog>
  );
}
