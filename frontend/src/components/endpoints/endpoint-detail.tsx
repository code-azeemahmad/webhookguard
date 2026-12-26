"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";

import { ErrorAlert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Confirm } from "@/components/ui/confirm";
import { Section } from "@/components/ui/section";
import { ApiError } from "@/lib/api";
import {
  type Endpoint,
  useDeleteEndpoint,
  useEndpoint,
  useSetPaused,
  useUpdateEndpoint,
} from "@/lib/endpoints";

import { CaptureSection } from "./capture-section";
import { SettingsFields } from "./settings-form";
import { SigningSection } from "./signing-section";
import { EndpointStatus } from "./status";
import { VerificationSection } from "./verification-section";

export function EndpointDetail({ id }: { id: string }) {
  const endpoint = useEndpoint(id);
  // Deleted: do not offer to change what is still in the cache.
  const gone = endpoint.error instanceof ApiError && endpoint.error.code === "ENDPOINT_NOT_FOUND";
  return (
    <>
      <p className="mb-4 text-sm">
        <Link href="/endpoints" className="text-action underline">
          All endpoints
        </Link>
      </p>
      <ErrorAlert error={endpoint.error} onRetry={() => void endpoint.refetch()} />
      {endpoint.isPending && <p role="status">Loading endpoint…</p>}
      {endpoint.data && !gone && <Detail endpoint={endpoint.data} />}
    </>
  );
}

function Detail({ endpoint }: { endpoint: Endpoint }) {
  const update = useUpdateEndpoint(endpoint.id);
  return (
    <>
      <Heading endpoint={endpoint} />
      <CaptureSection endpoint={endpoint} />
      <Section title="Delivery">
        <SettingsFields
          endpoint={endpoint}
          submitLabel="Save changes"
          error={update.error}
          save={update.mutateAsync}
        />
      </Section>
      <VerificationSection endpoint={endpoint} />
      <SigningSection endpoint={endpoint} />
      <DeleteSection endpoint={endpoint} />
    </>
  );
}

function Heading({ endpoint }: { endpoint: Endpoint }) {
  const setPaused = useSetPaused(endpoint.id);
  const [asking, setAsking] = useState(false);
  const paused = endpoint.status === "paused";
  const close = () => {
    setAsking(false);
    setPaused.reset();
  };
  return (
    <div className="space-y-3 pb-6">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <h1 className="text-2xl font-semibold break-words">{endpoint.name}</h1>
        <EndpointStatus status={endpoint.status} />
        <Button
          variant="secondary"
          className="ml-auto"
          pending={!asking && setPaused.isPending}
          onClick={() => (paused ? setPaused.mutate(false) : setAsking(true))}
        >
          {paused ? "Resume" : "Pause"}
        </Button>
      </div>
      <p className="text-sm">
        <Link href={`/events?endpoint_id=${endpoint.id}`} className="text-action underline">
          Events of this endpoint
        </Link>
      </p>
      {paused && (
        <p className="text-sm">
          Senders are told to try again later, and nothing is delivered until you resume.
        </p>
      )}
      {!asking && <ErrorAlert error={setPaused.error} />}
      {asking && (
        <Confirm
          title="Pause this endpoint?"
          action="Pause endpoint"
          pending={setPaused.isPending}
          error={setPaused.error}
          onConfirm={() => setPaused.mutate(true, { onSuccess: close })}
          onCancel={close}
        >
          <p>
            New requests are refused, with the advice to try again later. Not every sender does:
            GitHub, for example, does not. Events already stored wait until you resume.
          </p>
        </Confirm>
      )}
    </div>
  );
}

function DeleteSection({ endpoint }: { endpoint: Endpoint }) {
  const router = useRouter();
  const remove = useDeleteEndpoint(endpoint.id);
  const [asking, setAsking] = useState(false);
  return (
    <Section title="Delete">
      <p>Deleting an endpoint cannot be undone. Its past events stay visible.</p>
      <Button variant="danger" onClick={() => setAsking(true)}>
        Delete endpoint
      </Button>
      {asking && (
        <Confirm
          title={`Delete “${endpoint.name}”?`}
          action="Delete endpoint"
          danger
          pending={remove.isPending || remove.isSuccess}
          error={remove.error}
          onConfirm={() =>
            remove.mutate(undefined, { onSuccess: () => router.replace("/endpoints") })
          }
          onCancel={() => {
            setAsking(false);
            remove.reset();
          }}
        >
          <p>
            Its capture address stops working at once, and events that are still waiting are not
            delivered.
          </p>
        </Confirm>
      )}
    </Section>
  );
}
