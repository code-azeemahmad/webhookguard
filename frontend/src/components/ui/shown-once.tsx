"use client";

import { useEffect, useRef, useState } from "react";

import { Button } from "./button";

type Props = { label: string; value: string; hint: string; onDone: () => void };

/**
 * A credential that the API gives out once. The caller forgets it in `onDone`, and uses the value
 * as the key, so that a second one does not count as copied.
 */
export function ShownOnce({ label, value, hint, onDone }: Props) {
  const [copied, setCopied] = useState<"no" | "yes" | "failed">("no");

  // It replaces what had the focus. Moving there also makes screen readers announce it.
  const heading = useRef<HTMLParagraphElement>(null);
  useEffect(() => heading.current?.focus(), []);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(value); // missing on pages without https
      setCopied("yes");
    } catch {
      setCopied("failed");
    }
  };

  return (
    <div className="space-y-3 rounded border border-action bg-paper p-4">
      <p ref={heading} tabIndex={-1} className="font-medium">
        {label}
      </p>
      <p className="text-sm">{hint}</p>
      <code className="block rounded bg-wash p-3 font-mono text-sm break-all select-all">
        {value}
      </code>
      <div className="flex flex-wrap items-center gap-3">
        <Button onClick={() => void copy()}>Copy</Button>
        <Button variant="secondary" onClick={onDone}>
          I have saved it
        </Button>
        <p role="status" className="text-sm">
          {copied === "yes" && "Copied."}
          {copied === "failed" && "Your browser did not allow copying. Select the text instead."}
        </p>
      </div>
    </div>
  );
}
