"use client";

import { useSearchParams } from "next/navigation";

import { ErrorAlert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Time } from "@/components/ui/time";
import { useEndpoints } from "@/lib/endpoints";
import { type EventFilters as Filters, useEvents } from "@/lib/events";

import { EventFilters } from "./event-filters";
import { EventTable } from "./event-table";
import { filtersFrom } from "./filters";
import { FindEvent } from "./find-event";

export function EventList() {
  const filters = filtersFrom(useSearchParams());
  const endpoints = useEndpoints();
  return (
    <>
      <div className="flex flex-wrap items-end justify-between gap-4">
        <h1 className="text-2xl font-semibold">Events</h1>
        <FindEvent />
      </div>
      <div className="mt-6 space-y-6">
        <EventFilters filters={filters} endpoints={endpoints.data ?? []} />
        <Results filters={filters} />
      </div>
    </>
  );
}

function Results({ filters }: { filters: Filters }) {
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
      {!!events.data?.length && <EventTable events={events.data} />}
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
