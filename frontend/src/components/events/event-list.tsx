"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";

import { ErrorAlert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Time } from "@/components/ui/time";
import { useEndpoints } from "@/lib/endpoints";
import { type Event, type EventFilters as Filters, useEvents } from "@/lib/events";

import { EventFilters } from "./event-filters";
import { EventStatusLabel } from "./event-status";
import { filtersFrom } from "./filters";
import { FindEvent } from "./find-event";
import { errorText } from "./wording";

export function EventList() {
  const filters = filtersFrom(useSearchParams());
  const endpoints = useEndpoints();
  const names = new Map(endpoints.data?.map((endpoint) => [endpoint.id, endpoint.name]));
  const nameOf = (id: string) => names.get(id) ?? (endpoints.data ? "Deleted endpoint" : "…");
  return (
    <>
      <div className="flex flex-wrap items-end justify-between gap-4">
        <h1 className="text-2xl font-semibold">Events</h1>
        <FindEvent />
      </div>
      <div className="mt-6 space-y-6">
        <EventFilters
          key={JSON.stringify([filters, endpoints.isSuccess])}
          filters={filters}
          endpoints={endpoints.data ?? []}
        />
        <Results filters={filters} nameOf={nameOf} />
      </div>
    </>
  );
}

type ResultsProps = { filters: Filters; nameOf: (endpointId: string) => string };

function Results({ filters, nameOf }: ResultsProps) {
  const events = useEvents(filters);
  const filtered = Object.keys(filters).length > 0;
  return (
    <div className="space-y-4">
      <ErrorAlert error={events.error} onRetry={() => void events.refetch()} />
      {events.isPending && <p role="status">Loading events…</p>}
      {events.data && (
        <div className="flex flex-wrap items-center justify-between gap-3 text-sm text-muted">
          <p role="status">
            As of <Time value={new Date(events.dataUpdatedAt).toISOString()} />
            {events.error && ". This may be out of date."}
          </p>
          <Button
            variant="secondary"
            pending={events.isRefetching}
            onClick={() => void events.refetch()}
          >
            Refresh
          </Button>
        </div>
      )}
      {events.data?.length === 0 && (
        <p>
          {filtered
            ? "No event matches these filters."
            : "No events yet. They appear here as soon as something arrives at one of your capture addresses."}
        </p>
      )}
      {!!events.data?.length && <Table events={events.data} nameOf={nameOf} />}
      {events.hasNextPage && (
        <Button
          variant="secondary"
          pending={events.isFetchingNextPage}
          onClick={() => void events.fetchNextPage()}
        >
          Show older events
        </Button>
      )}
    </div>
  );
}

const COLUMNS = ["Event", "Endpoint", "Received", "Status", "Attempts", "Next attempt", "Last error"];
const CELL = "px-4 py-3";

function Table({ events, nameOf }: { events: Event[]; nameOf: ResultsProps["nameOf"] }) {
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
          </tr>
        </thead>
        <tbody className="divide-y divide-line">
          {events.map((event) => (
            <tr key={event.id}>
              <th scope="row" className={`${CELL} font-normal`}>
                <Link href={`/events/${event.id}`} className="font-mono text-action underline">
                  <span className="sr-only">{event.id}</span>
                  {/* The end: IDs made at about the same time begin alike. */}
                  <span aria-hidden title={event.id}>
                    …{event.id.slice(-8)}
                  </span>
                </Link>
              </th>
              <td className={CELL}>{nameOf(event.endpoint_id)}</td>
              <td className={`${CELL} whitespace-nowrap`}>
                <Time value={event.received_at} />
              </td>
              <td className={CELL}>
                <EventStatusLabel status={event.status} />
              </td>
              <td className={`${CELL} tabular-nums`}>{event.attempt_count}</td>
              <td className={`${CELL} whitespace-nowrap`}>
                {event.status === "retry_scheduled" && event.next_attempt_at && (
                  <Time value={event.next_attempt_at} />
                )}
              </td>
              <td className={`${CELL} min-w-48`}>
                {event.last_error && errorText(event.last_error)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
