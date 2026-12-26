"use client";

import Link from "next/link";
import { type ReactNode, useRef } from "react";

import { ErrorAlert } from "@/components/ui/alert";
import { Section } from "@/components/ui/section";
import { Time } from "@/components/ui/time";
import { type Endpoint, useEndpoints } from "@/lib/endpoints";
import { type EventDetail as Detail, useEvent } from "@/lib/events";

import { EventStatusLabel } from "./event-status";
import { HeaderList, Payload } from "./payload";
import { Replay } from "./replay";
import { Timeline } from "./timeline";
import { errorText } from "./wording";

export function EventDetail({ id }: { id: string }) {
  const event = useEvent(id);
  return (
    <>
      <p className="mb-4 text-sm">
        <Link href="/events" className="text-action underline">
          All events
        </Link>
      </p>
      <ErrorAlert error={event.error} onRetry={() => void event.refetch()} />
      {event.isPending && <p role="status">Loading event…</p>}
      {event.data && <Loaded event={event.data} />}
    </>
  );
}

function Loaded({ event }: { event: Detail }) {
  const heading = useRef<HTMLHeadingElement>(null);
  const endpoints = useEndpoints();
  const endpoint = endpoints.data?.find(({ id }) => id === event.endpoint_id);
  const paused = endpoint?.status === "paused";
  return (
    <>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <h1 ref={heading} tabIndex={-1} className="text-2xl font-semibold">
          Event
        </h1>
        <span role="status">
          <EventStatusLabel status={event.status} />
        </span>
        <div className="ml-auto">
          {/* The button goes away then, and the focus must not go with it. */}
          <Replay event={event} paused={paused} onReplayed={() => heading.current?.focus()} />
        </div>
      </div>
      <Facts event={event} endpoint={endpoint} deleted={endpoints.isSuccess && !endpoint} />
      <Section title="Attempts">
        <Timeline event={event} paused={paused} />
      </Section>
      <Section title="Request">
        <Request event={event} />
      </Section>
    </>
  );
}

type FactsProps = { event: Detail; endpoint: Endpoint | undefined; deleted: boolean };

function Facts({ event, endpoint, deleted }: FactsProps) {
  return (
    <dl className="my-6 grid gap-x-6 gap-y-2 text-sm sm:grid-cols-[max-content_1fr]">
      <Fact name="Event ID">
        <code className="font-mono break-all">{event.id}</code>
      </Fact>
      <Fact name="Endpoint">
        {endpoint ? (
          <Link href={`/endpoints/${endpoint.id}`} className="text-action underline">
            {endpoint.name}
          </Link>
        ) : (
          deleted && "Deleted endpoint"
        )}
      </Fact>
      <Fact name="Received">
        <Time value={event.received_at} />
      </Fact>
      {event.delivered_at && (
        <Fact name="Delivered">
          <Time value={event.delivered_at} />
        </Fact>
      )}
      {event.last_error && <Fact name="Last error">{errorText(event.last_error)}</Fact>}
      <Fact name="Sender's signature">
        {event.signature_verified ? "Checked and valid" : "Not checked"}
      </Fact>
    </dl>
  );
}

function Fact({ name, children }: { name: string; children: ReactNode }) {
  return (
    <div className="contents">
      <dt className="text-muted">{name}</dt>
      <dd>{children}</dd>
    </div>
  );
}

function Request({ event }: { event: Detail }) {
  const { request } = event;
  if (!request) return <p>The request is not shown.</p>;
  const { body } = request;
  return (
    <>
      <p className="text-sm text-muted">
        A value is replaced by [redacted] if the name of its field suggests a secret. Others are
        shown, so check before you share this page. Deliveries send the original.
      </p>
      <h3 className="font-medium">Headers</h3>
      <HeaderList headers={request.headers} />
      {request.query_string && (
        <>
          <h3 className="font-medium">Query string</h3>
          <Payload label="Query string" text={request.query_string} />
        </>
      )}
      <h3 className="font-medium">Body ({body.size.toLocaleString("en")} bytes)</h3>
      {body.encoding === "base64" && <p className="text-sm">Not text, so it is shown as Base64.</p>}
      {body.truncated && <p className="text-sm">Only the beginning is shown.</p>}
      {body.size === 0 ? <p>Empty.</p> : <Payload label="Body" text={body.content} />}
    </>
  );
}
