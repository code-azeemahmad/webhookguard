"use client";

import Link from "next/link";

import { Time } from "@/components/ui/time";
import { useEndpoints } from "@/lib/endpoints";
import { type Event, isUnfinished } from "@/lib/events";

import { EventStatusLabel } from "./event-status";
import { errorText } from "./wording";

const COLUMNS = ["Event", "Endpoint", "Received", "Status", "Attempts", "Next attempt", "Last error"];
const CELL = "px-3 py-3";

export function EventTable({ events }: { events: Event[] }) {
  const endpoints = useEndpoints();
  const names = new Map(endpoints.data?.map((endpoint) => [endpoint.id, endpoint.name]));
  const nameOf = (id: string) => names.get(id) ?? (endpoints.data ? "Deleted endpoint" : "…");
  const isPaused = (id: string) =>
    !!endpoints.data?.some((endpoint) => endpoint.id === id && endpoint.status === "paused");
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
                  <span aria-hidden title={event.id}>
                    {event.id.slice(0, 8)}…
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
                {isUnfinished(event) && isPaused(event.endpoint_id)
                  ? "Endpoint paused"
                  : event.status === "retry_scheduled" &&
                    event.next_attempt_at && <Time value={event.next_attempt_at} />}
              </td>
              <td className={`${CELL} min-w-44`}>
                {event.last_error && errorText(event.last_error)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
