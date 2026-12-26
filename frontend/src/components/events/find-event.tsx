"use client";

import { useRouter } from "next/navigation";
import { type FormEvent, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { Field } from "@/components/ui/field";

const EVENT_ID = /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;

/** Opens an event by its ID, which receivers find in the header X-WebhookGuard-Event-Id. */
export function FindEvent() {
  const router = useRouter();
  const input = useRef<HTMLInputElement>(null);
  const [error, setError] = useState<string>();

  const open = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const id = String(new FormData(event.currentTarget).get("id") ?? "").trim();
    if (EVENT_ID.test(id)) return router.push(`/events/${id.toLowerCase()}`);
    setError("Enter a whole event ID.");
    input.current?.focus(); // so that the error is read out
  };

  return (
    <form onSubmit={open} aria-label="Find an event" className="flex items-end gap-3">
      <Field ref={input} label="Event ID" name="id" error={error} className="w-full sm:w-80" />
      <Button type="submit" variant="secondary">
        Open
      </Button>
    </form>
  );
}
