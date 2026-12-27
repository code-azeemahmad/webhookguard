"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import type { ReactNode } from "react";

import { EventTable } from "@/components/events/event-table";
import { addressOf } from "@/components/events/filters";
import { duration } from "@/components/events/wording";
import { ErrorAlert } from "@/components/ui/alert";
import { AsOf } from "@/components/ui/as-of";
import { buttonStyle } from "@/components/ui/button";
import { Time } from "@/components/ui/time";
import { useEndpoints } from "@/lib/endpoints";
import { useRecentEvents } from "@/lib/events";
import { type Overview as Figures, useOverview } from "@/lib/overview";
import { useUsage } from "@/lib/usage";

import { COUNT, successRate } from "./numbers";
import { periodFrom, PeriodLinks } from "./period";
import { UsageToday } from "./usage";

export function Overview() {
  const period = periodFrom(useSearchParams().get("period"));
  const overview = useOverview(period);
  const recent = useRecentEvents();
  const usage = useUsage();
  const refresh = () => {
    void overview.refetch();
    void recent.refetch();
    void usage.refetch();
  };
  return (
    <>
      <div className="flex flex-wrap items-end justify-between gap-4">
        <h1 className="text-2xl font-semibold">Overview</h1>
        <PeriodLinks chosen={period} hrefOf={(choice) => `/overview?period=${choice}`} />
      </div>

      <div className="mt-6 space-y-4">
        <ErrorAlert error={overview.error} onRetry={() => void overview.refetch()} />
        {overview.isPending && <p role="status">Loading figures…</p>}
        {overview.data && (
          <>
            <AsOf
              at={overview.dataUpdatedAt}
              outdated={!!overview.error}
              pending={overview.isRefetching || recent.isRefetching}
              onRefresh={refresh}
            />
            <FigureList figures={overview.data} />
          </>
        )}
      </div>

      <UsageToday />

      <section aria-labelledby="latest" className="mt-10 space-y-4">
        <h2 id="latest" className="text-lg font-semibold">
          Latest events
        </h2>
        <ErrorAlert error={recent.error} onRetry={() => void recent.refetch()} />
        {recent.isPending && <p role="status">Loading events…</p>}
        {recent.data?.length === 0 && <NothingYet />}
        {!!recent.data?.length && (
          <>
            <p className="text-sm text-muted">
              As of <Time value={new Date(recent.dataUpdatedAt).toISOString()} />, whatever the
              period above
            </p>
            <EventTable events={recent.data} />
            <Link href="/events" className="inline-block text-sm text-action underline">
              All events
            </Link>
          </>
        )}
      </section>
    </>
  );
}

function NothingYet() {
  const endpoints = useEndpoints();
  if (endpoints.data?.length !== 0) {
    return (
      <p>No events yet. They appear here as soon as something arrives at a capture address.</p>
    );
  }
  return (
    <>
      <p>Create an endpoint to get an address that your provider can send webhooks to.</p>
      <Link href="/endpoints/new" className={buttonStyle()}>
        Create endpoint
      </Link>
    </>
  );
}

function FigureList({ figures }: { figures: Figures }) {
  const { received, delivered, dead, waiting, cancelled, delivery_time_ms: time } = figures;
  const since = { received_from: figures.received_from };
  return (
    <dl className="grid grid-cols-2 gap-x-8 gap-y-6 rounded border border-line bg-paper p-6 lg:grid-cols-4">
      <Figure
        name="Success rate"
        note={delivered + dead ? "Delivered, out of all delivered or failed" : "Nothing finished yet"}
        wide
      >
        {successRate(figures)}
      </Figure>
      <Figure
        name="Delivery time"
        note={
          time
            ? `Half arrived within this time, and 95% within ${duration(time.p95).replaceAll(" ", "\u00a0")}. Retries count, replays do not`
            : delivered
              ? "Only replayed webhooks were delivered. They have no delivery time"
              : "Nothing delivered yet"
        }
        wide
      >
        {time ? duration(time.median) : "–"}
      </Figure>
      <Figure name="Received" href={addressOf(since)}>
        {COUNT.format(received)}
      </Figure>
      <Figure name="Delivered" href={addressOf({ ...since, status: "delivered" })}>
        {COUNT.format(delivered)}
      </Figure>
      <Figure name="Failed" href={addressOf({ ...since, status: "dead" })} note="Given up">
        {COUNT.format(dead)}
      </Figure>
      <Figure
        name="Waiting"
        note={cancelled ? `Also ${COUNT.format(cancelled)} cancelled` : "For delivery or a retry"}
      >
        {COUNT.format(waiting)}
      </Figure>
    </dl>
  );
}

type FigureProps = {
  name: string;
  children: ReactNode;
  note?: string;
  href?: string;
  wide?: boolean;
};

function Figure({ name, children, note, href, wide = false }: FigureProps) {
  return (
    <div className={wide ? "col-span-2" : undefined}>
      <dt className="text-sm text-muted">{name}</dt>
      <dd className={`mt-1 font-semibold ${wide ? "text-4xl" : "text-2xl"}`}>
        {href ? (
          <Link href={href} className="underline decoration-line underline-offset-4 hover:decoration-ink">
            {children}
          </Link>
        ) : (
          children
        )}
      </dd>
      {note && <dd className="mt-1 max-w-sm text-sm text-muted">{note}</dd>}
    </div>
  );
}
