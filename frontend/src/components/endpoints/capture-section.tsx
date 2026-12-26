"use client";

import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Confirm } from "@/components/ui/confirm";
import { Section } from "@/components/ui/section";
import { ShownOnce } from "@/components/ui/shown-once";
import { type Endpoint, useReplaceCaptureUrl } from "@/lib/endpoints";

export function CaptureSection({ endpoint }: { endpoint: Endpoint }) {
  const replace = useReplaceCaptureUrl(endpoint.id);
  const [asking, setAsking] = useState(false);
  const [url, setUrl] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);

  const confirm = () =>
    replace.mutate(undefined, {
      onSuccess: (issued) => {
        setUrl(issued.capture_url);
        setAsking(false);
      },
    });

  return (
    <Section title="Capture address">
      {url ? (
        <ShownOnce
          key={url}
          label="New capture address"
          value={url}
          hint="Enter this address at the sender. Copy it now: it is not shown again. The old one no longer works."
          onDone={() => {
            setUrl(null);
            setSaved(true);
            replace.reset(); // it holds the address too
          }}
        />
      ) : (
        <>
          <p>
            The sender&apos;s address ends in a secret that begins with{" "}
            <code className="font-mono text-sm">{endpoint.capture_token_prefix}</code>. It was shown
            when it was created. If you have lost it, or it has leaked, replace it.
          </p>
          <Button variant="secondary" autoFocus={saved} onClick={() => setAsking(true)}>
            Replace capture address
          </Button>
        </>
      )}
      {asking && (
        <Confirm
          title="Replace the capture address?"
          action="Replace address"
          danger
          pending={replace.isPending}
          error={replace.error}
          onConfirm={confirm}
          onCancel={() => {
            setAsking(false);
            replace.reset();
          }}
        >
          <p>
            The current address stops working at once. Events sent to it are lost until you have
            entered the new address at the sender.
          </p>
        </Confirm>
      )}
    </Section>
  );
}
