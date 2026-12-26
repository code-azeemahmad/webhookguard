"use client";

import { type FormEvent, useRef, useState } from "react";
import { flushSync } from "react-dom";

import { ErrorAlert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Confirm } from "@/components/ui/confirm";
import { Field } from "@/components/ui/field";
import { Section } from "@/components/ui/section";
import { Select } from "@/components/ui/select";
import { ShownOnce } from "@/components/ui/shown-once";
import { Time } from "@/components/ui/time";
import { type ApiKey, useApiKeys, useCreateApiKey, useRevokeApiKey } from "@/lib/api-keys";

export function ApiKeys() {
  const keys = useApiKeys();
  const [revoking, setRevoking] = useState<ApiKey | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const revoke = useRevokeApiKey();
  const close = () => {
    setRevoking(null);
    revoke.reset();
  };
  return (
    <>
      <h1 ref={heading} tabIndex={-1} className="text-2xl font-semibold">
        API keys
      </h1>
      <p className="mt-2 mb-6 max-w-2xl">
        With a key, your own programs can use the API: manage endpoints, list events and replay
        them. A key never sees what an event contains, and cannot change the destination of an
        existing endpoint.
      </p>
      <div className="mb-8 space-y-4">
        <ErrorAlert error={keys.error} onRetry={() => void keys.refetch()} />
        {keys.isPending && <p role="status">Loading API keys…</p>}
        {keys.data?.length === 0 && <p>You have no API keys.</p>}
        {!!keys.data?.length && <Table keys={keys.data} onRevoke={setRevoking} />}
      </div>
      <CreateKey />
      {revoking && (
        <Confirm
          title={`Revoke “${revoking.name}”?`}
          action="Revoke key"
          danger
          pending={revoke.isPending}
          error={revoke.error}
          onConfirm={() =>
            revoke.mutate(revoking.id, {
              onSuccess: () => {
                flushSync(close); // the dialog first gives the focus back, to a row that goes away
                heading.current?.focus();
              },
            })
          }
          onCancel={close}
        >
          <p>Programs that use this key are refused at once. This cannot be undone.</p>
        </Confirm>
      )}
    </>
  );
}

const COLUMNS = ["Name", "Begins with", "Created", "Last used", "Expires"];
const CELL = "px-4 py-3";

function Table({ keys, onRevoke }: { keys: ApiKey[]; onRevoke: (key: ApiKey) => void }) {
  return (
    <div className="overflow-x-auto rounded border border-line bg-paper">
      <table className="w-full text-left text-sm">
        <thead className="border-b border-line text-muted">
          <tr>
            {COLUMNS.map((name) => (
              <th key={name} scope="col" className={`${CELL} font-medium whitespace-nowrap`}>
                {name}
              </th>
            ))}
            <td />
          </tr>
        </thead>
        <tbody className="divide-y divide-line">
          {keys.map((key) => (
            <tr key={key.id}>
              <th scope="row" className={`${CELL} font-medium`}>
                {key.name}
              </th>
              <td className={`${CELL} font-mono`}>{key.key_prefix}</td>
              <td className={CELL}>
                <Time value={key.created_at} />
              </td>
              <td className={CELL}>
                {key.last_used_at ? <Time value={key.last_used_at} /> : "Never"}
              </td>
              <td className={CELL}>
                <Expiry at={key.expires_at} />
              </td>
              <td className={`${CELL} text-right`}>
                <Button
                  variant="secondary"
                  aria-label={`Revoke ${key.name}`}
                  onClick={() => onRevoke(key)}
                >
                  Revoke
                </Button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Expiry({ at }: { at: string | null }) {
  const [now] = useState(() => Date.now());
  if (!at) return "Never";
  return (
    <>
      {Date.parse(at) <= now && <span className="font-medium text-dead">Expired: </span>}
      <Time value={at} />
    </>
  );
}

const NEVER = "never";
const LIFETIMES: Record<string, string> = {
  "30": "30 days",
  "90": "90 days",
  "365": "1 year",
  [NEVER]: "Never",
};
const MAX_NAME = 100;

function CreateKey() {
  const create = useCreateApiKey();
  const [name, setName] = useState("");
  const [lifetime, setLifetime] = useState("90");
  const [key, setKey] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);

  if (key) {
    return (
      <Section title="Create an API key">
        <ShownOnce
          key={key}
          label="Your new API key"
          value={key}
          hint="Copy it now: it is not shown again. Send it in the header “Authorization: Bearer …”."
          onDone={() => {
            setKey(null);
            setSaved(true);
            create.reset(); // it holds the key too
          }}
        />
      </Section>
    );
  }

  const submit = (event: FormEvent) => {
    event.preventDefault();
    const expires_in_days = lifetime === NEVER ? null : Number(lifetime);
    create.mutate(
      { name: name.trim(), expires_in_days },
      {
        onSuccess: (issued) => {
          setKey(issued.key);
          setName("");
        },
      },
    );
  };
  return (
    <Section title="Create an API key">
      <form noValidate method="post" onSubmit={submit} className="space-y-5">
        <ErrorAlert error={create.error} />
        <Field
          label="Name"
          hint="What uses it, such as “Billing server”."
          maxLength={MAX_NAME}
          autoFocus={saved}
          value={name}
          onChange={(event) => setName(event.target.value)}
        />
        <Select
          label="Expires after"
          options={LIFETIMES}
          value={lifetime}
          onChange={(event) => setLifetime(event.target.value)}
        />
        <Button type="submit" pending={create.isPending} disabled={!name.trim()}>
          Create key
        </Button>
        <p role="status" className="text-sm">
          {create.isPending && "Stay on this page: the key is shown only here, and only once."}
        </p>
      </form>
    </Section>
  );
}
