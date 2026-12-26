"use client";

import { useState } from "react";

import { ErrorAlert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Confirm } from "@/components/ui/confirm";
import { Section } from "@/components/ui/section";
import { ShownOnce } from "@/components/ui/shown-once";
import { Time } from "@/components/ui/time";
import { type Endpoint, useCreateSigningSecret, useStopSigning } from "@/lib/endpoints";

export function SigningSection({ endpoint }: { endpoint: Endpoint }) {
  const { enabled, secret_created_at, old_secret_expires_at } = endpoint.signing;
  const create = useCreateSigningSecret(endpoint.id);
  const stop = useStopSigning(endpoint.id);
  const [asking, setAsking] = useState<"create" | "stop" | null>(null);
  const [expireOldNow, setExpireOldNow] = useState(false);
  const [secret, setSecret] = useState<string | null>(null);

  const close = () => {
    setAsking(null);
    setExpireOldNow(false);
    create.reset();
    stop.reset();
  };
  const issue = () =>
    create.mutate(enabled && expireOldNow, {
      onSuccess: (issued) => {
        setSecret(issued.signing_secret);
        close();
      },
    });

  return (
    <Section title="Signed deliveries">
      <p>
        {enabled
          ? "Every delivery is signed, so your server can check that it comes from WebhookGuard."
          : "Deliveries are not signed. With a signing secret, your server can check that they come from WebhookGuard."}
      </p>
      {enabled && secret_created_at && (
        <p className="text-sm text-muted">
          Secret created <Time value={secret_created_at} />.
          {old_secret_expires_at && (
            <>
              {" "}
              The previous one also signs until <Time value={old_secret_expires_at} />.
            </>
          )}
        </p>
      )}
      {secret && (
        <ShownOnce
          key={secret}
          label="Signing secret"
          value={secret}
          hint="Store it on your server. Copy it now: it is not shown again."
          onDone={() => setSecret(null)}
        />
      )}
      <div className="flex flex-wrap gap-3">
        <Button variant="secondary" onClick={() => (enabled ? setAsking("create") : issue())} pending={!asking && create.isPending}>
          {enabled ? "Replace signing secret" : "Create signing secret"}
        </Button>
        {enabled && (
          <Button variant="secondary" onClick={() => setAsking("stop")}>
            Stop signing
          </Button>
        )}
      </div>
      {!asking && <ErrorAlert error={create.error} />}
      {asking === "create" && (
        <Confirm
          title="Replace the signing secret?"
          action="Replace secret"
          pending={create.isPending}
          error={create.error}
          onConfirm={issue}
          onCancel={close}
        >
          {old_secret_expires_at ? (
            <p>
              The secret was replaced recently, and the one before it still signs until{" "}
              <Time value={old_secret_expires_at} />. Wait until then, or end all older secrets now.
            </p>
          ) : (
            <p>
              For 24 hours, deliveries are signed with both secrets, so you can change your server
              without a gap.
            </p>
          )}
          <Checkbox
            label={
              old_secret_expires_at
                ? "Stop using all older secrets now"
                : "The old secret has leaked: stop using it now"
            }
            checked={expireOldNow}
            onChange={(event) => setExpireOldNow(event.target.checked)}
          />
        </Confirm>
      )}
      {asking === "stop" && (
        <Confirm
          title="Stop signing deliveries?"
          action="Stop signing"
          danger
          pending={stop.isPending}
          error={stop.error}
          onConfirm={() => stop.mutate(undefined, { onSuccess: close })}
          onCancel={close}
        >
          <p>
            If your server checks the signature, it will refuse every delivery from now on. The
            secret is deleted.
          </p>
        </Confirm>
      )}
    </Section>
  );
}
