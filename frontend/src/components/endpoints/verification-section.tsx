"use client";

import { type FormEvent, useState } from "react";

import { ErrorAlert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Confirm } from "@/components/ui/confirm";
import { Field } from "@/components/ui/field";
import { Section } from "@/components/ui/section";
import { Select } from "@/components/ui/select";
import { Time } from "@/components/ui/time";
import {
  type Endpoint,
  type Provider,
  useConfigureVerification,
  useStopVerification,
  type Verification,
} from "@/lib/endpoints";

const PROVIDER_NAMES: Record<Provider, string> = {
  stripe: "Stripe",
  github: "GitHub",
  shopify: "Shopify",
};
const REASONS: Record<NonNullable<Verification["last_rejection_reason"]>, string> = {
  missing: "it had no signature",
  invalid: "the signature was wrong",
  expired: "the signature was too old",
};

export function VerificationSection({ endpoint }: { endpoint: Endpoint }) {
  const { verification } = endpoint;
  const stop = useStopVerification(endpoint.id);
  const [editing, setEditing] = useState(false);
  const [edited, setEdited] = useState(false);
  const [stopping, setStopping] = useState(false);
  const closeStop = () => {
    setStopping(false);
    stop.reset();
  };

  return (
    <Section title="Accepted senders">
      <Current verification={verification} />
      {editing ? (
        <SecretForm
          endpointId={endpoint.id}
          verification={verification}
          onClose={() => {
            setEditing(false);
            setEdited(true);
          }}
        />
      ) : (
        <div className="flex flex-wrap gap-3">
          <Button variant="secondary" autoFocus={edited} onClick={() => setEditing(true)}>
            {verification.enabled ? "Change provider or secret" : "Check signatures"}
          </Button>
          {verification.enabled && (
            <Button variant="secondary" onClick={() => setStopping(true)}>
              Stop checking
            </Button>
          )}
        </div>
      )}
      {stopping && (
        <Confirm
          title="Stop checking signatures?"
          action="Stop checking"
          danger
          pending={stop.isPending}
          error={stop.error}
          onConfirm={() => stop.mutate(undefined, { onSuccess: closeStop })}
          onCancel={closeStop}
        >
          <p>
            Anyone who has the capture address can then send events that reach your server. The
            provider&apos;s secret is deleted here.
          </p>
        </Confirm>
      )}
    </Section>
  );
}

function Current({ verification }: { verification: Verification }) {
  const { enabled, provider, old_secret_expires_at, last_rejected_at, last_rejection_reason } =
    verification;
  if (!enabled || !provider) {
    return (
      <p>
        Every request to the capture address is accepted. If your sender is Stripe, GitHub or
        Shopify, WebhookGuard can refuse requests that they did not sign.
      </p>
    );
  }
  return (
    <>
      <p>Only requests signed by {PROVIDER_NAMES[provider]} are accepted.</p>
      {old_secret_expires_at && (
        <p className="text-sm text-muted">
          The previous secret is accepted until <Time value={old_secret_expires_at} />.
        </p>
      )}
      {last_rejected_at && last_rejection_reason && (
        <p className="rounded border border-waiting bg-waiting-wash px-4 py-3 text-sm">
          A request was refused at <Time value={last_rejected_at} />:{" "}
          {REASONS[last_rejection_reason]}.
          {last_rejection_reason === "invalid" &&
            " If this keeps happening, the secret entered here is probably not the provider's."}
        </p>
      )}
    </>
  );
}

type SecretFormProps = { endpointId: string; verification: Verification; onClose: () => void };

function SecretForm({ endpointId, verification, onClose }: SecretFormProps) {
  const configure = useConfigureVerification(endpointId);
  const [provider, setProvider] = useState<Provider>(verification.provider ?? "stripe");
  const [secret, setSecret] = useState("");
  const [expireOldNow, setExpireOldNow] = useState(false);
  const current = verification.enabled ? verification.provider : null;
  const replacing = provider === current;

  const submit = (event: FormEvent) => {
    event.preventDefault();
    configure.mutate(
      { provider, secret, expire_old_now: replacing && expireOldNow },
      { onSuccess: onClose },
    );
  };

  return (
    <form noValidate method="post" className="space-y-5" onSubmit={submit}>
      <ErrorAlert error={configure.error} />
      <Select
        label="Provider"
        options={PROVIDER_NAMES}
        autoFocus
        value={provider}
        onChange={(event) => setProvider(event.target.value as Provider)}
      />
      <Field
        label="Webhook secret"
        type="password"
        autoComplete="off"
        hint={`The secret that ${PROVIDER_NAMES[provider]} shows for this webhook, not an API key. It is not shown here again.`}
        value={secret}
        onChange={(event) => setSecret(event.target.value)}
      />
      {current && !replacing && (
        <p className="text-sm">
          Requests signed by {PROVIDER_NAMES[current]} are refused as soon as you save.
        </p>
      )}
      {replacing && (
        <Checkbox
          label="The old secret has leaked: stop accepting it now, not after 24 hours"
          checked={expireOldNow}
          onChange={(event) => setExpireOldNow(event.target.checked)}
        />
      )}
      <div className="flex gap-3">
        <Button type="submit" pending={configure.isPending} disabled={!secret}>
          Save secret
        </Button>
        <Button variant="secondary" disabled={configure.isPending} onClick={onClose}>
          Cancel
        </Button>
      </div>
    </form>
  );
}
