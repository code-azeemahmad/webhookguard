"use client";

import { useRouter, useSearchParams } from "next/navigation";

import { duration } from "@/components/events/wording";
import { COUNT } from "@/components/overview/numbers";
import { periodFrom, PeriodLinks } from "@/components/overview/period";
import { ErrorAlert } from "@/components/ui/alert";
import { AsOf } from "@/components/ui/as-of";
import { Select } from "@/components/ui/select";
import { type Bucket, type Report, useReport } from "@/lib/analytics";
import { useEndpoints } from "@/lib/endpoints";
import type { Period } from "@/lib/overview";

import { Chart, type Series } from "./chart";
import { countScale, timeScale } from "./scale";
import { BucketTable, EndpointTable } from "./tables";

const COMPACT = new Intl.NumberFormat("en", { notation: "compact" });
const COMPACT_FROM = 10_000;
const MOMENT_PARTS = {
  month: "short",
  day: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
} as const;
const MOMENT = new Intl.DateTimeFormat("en", MOMENT_PARTS);
// For periods in which the clocks change: an hour may come twice.
const ZONED = new Intl.DateTimeFormat("en", { ...MOMENT_PARTS, timeZoneName: "short" });
const CLOCK = new Intl.DateTimeFormat("en", { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
const DATE = new Intl.DateTimeFormat("en", { month: "short", day: "numeric" });
/** How the time axis is labelled: every how many parts, and how. */
const AXIS: Record<Period, { every: number; format: Intl.DateTimeFormat }> = {
  "24h": { every: 4, format: CLOCK },
  "7d": { every: 4, format: DATE },
  "30d": { every: 6, format: DATE },
};

function addressOf(period: Period, endpoint: string | null): string {
  const query = new URLSearchParams({ period, ...(endpoint && { endpoint_id: endpoint }) });
  return `/analytics?${query}`;
}

export function Analytics() {
  const router = useRouter();
  const params = useSearchParams();
  const period = periodFrom(params.get("period"));
  const endpoint = params.get("endpoint_id") || null;
  const report = useReport(period, endpoint);
  const endpoints = useEndpoints();

  const names = Object.fromEntries(endpoints.data?.map(({ id, name }) => [id, name]) ?? []);
  const nameOf = (id: string) => names[id] ?? (endpoints.data ? "Deleted endpoint" : "…");
  const options: Record<string, string> = { "": "All endpoints", ...names };
  if (endpoint && !names[endpoint]) {
    options[endpoint] = endpoints.data ? "Deleted or unknown endpoint" : "…";
  }

  return (
    <>
      <h1 className="text-2xl font-semibold">Analytics</h1>
      <div className="mt-4 flex flex-wrap items-end gap-x-6 gap-y-4">
        <PeriodLinks chosen={period} hrefOf={(choice) => addressOf(choice, endpoint)} />
        <Select
          label="Endpoint"
          options={options}
          value={endpoint ?? ""}
          onChange={({ target }) => router.push(addressOf(period, target.value))}
          className="w-64 max-w-full"
        />
      </div>
      <div className="mt-6 space-y-4">
        <ErrorAlert error={report.error} onRetry={() => void report.refetch()} />
        <ErrorAlert error={endpoints.error} onRetry={() => void endpoints.refetch()} />
        {report.isPending && <p role="status">Loading figures…</p>}
        {report.data && (
          <>
            {!report.isPlaceholderData && (
              <AsOf
                at={report.dataUpdatedAt}
                outdated={!!report.error}
                pending={report.isRefetching}
                onRefresh={() => void report.refetch()}
              />
            )}
            {report.isPlaceholderData && (
              <p role="status" className="flex min-h-10 items-center text-sm text-muted">
                Loading figures…
              </p>
            )}
            <div
              aria-busy={report.isPlaceholderData}
              className="space-y-4 transition-opacity aria-busy:opacity-50"
            >
              <Results report={report.data} nameOf={nameOf} />
            </div>
          </>
        )}
      </div>
    </>
  );
}

function Results({ report, nameOf }: { report: Report; nameOf: (id: string) => string }) {
  const { buckets, endpoints } = report;
  if (!endpoints.length) return <p>No webhooks were received in this period.</p>;

  const starts = buckets.map(({ starts_at }) => new Date(starts_at));
  const clocksChange = new Set(starts.map((start) => start.getTimezoneOffset())).size > 1;
  const parts = starts.map((start) => {
    return (clocksChange ? ZONED : MOMENT).formatRange(start, new Date(start.getTime() + report.bucket_seconds * 1000));
  });
  return (
    <>
      <Charts report={report} parts={parts} />
      <p className="text-sm text-muted">
        Times are in your time zone, {Intl.DateTimeFormat().resolvedOptions().timeZone}.
      </p>
      <details>
        <summary className="w-fit cursor-pointer py-2 text-sm text-action underline">
          Values of the charts as a table
        </summary>
        <div className="mt-2">
          <BucketTable rows={buckets} parts={parts} />
        </div>
      </details>
      <section aria-labelledby="by-endpoint" className="space-y-4 pt-4">
        <h2 id="by-endpoint" className="text-lg font-semibold">
          By endpoint
        </h2>
        <EndpointTable rows={endpoints} since={report.received_from} nameOf={nameOf} />
        <p className="max-w-prose text-sm text-muted">
          Success rate: delivered, out of all delivered or failed. Times are from receipt to
          delivery; retries count, replays do not.
        </p>
      </section>
    </>
  );
}

function Charts({ report, parts }: { report: Report; parts: string[] }) {
  const { buckets, period } = report;
  const { every, format } = AXIS[period];
  const labels = new Map(
    buckets.flatMap(({ starts_at }, index) =>
      index % every ? [] : [[index, format.format(new Date(starts_at))] as const],
    ),
  );
  const count = (name: string, colour: string, key: CountKey): Series => ({
    name,
    colour,
    values: buckets.map((bucket) => bucket[key]),
  });
  const time = (name: string, colour: string, key: "median" | "p95"): Series => ({
    name,
    colour,
    values: buckets.map(({ delivery_time_ms }) => delivery_time_ms?.[key] ?? null),
  });
  const total = (key: CountKey) => buckets.reduce((sum, bucket) => sum + bucket[key], 0);
  const common = { parts, labels };
  const counts = (key: CountKey) => ({
    ...common,
    kind: "columns" as const,
    scale: countScale(Math.max(...buckets.map((bucket) => bucket[key]))),
    format: (value: number) => COUNT.format(value),
    formatTick: (value: number) => (value < COMPACT_FROM ? COUNT : COMPACT).format(value),
    note: `${COUNT.format(total(key))} in all`,
  });
  const times = [
    time("Median", "text-chart-median", "median"),
    time("95% within", "text-chart-p95", "p95"),
  ];
  const known = times.flatMap(({ values }) => values.filter((value) => value !== null));

  return (
    <div className="grid gap-4 lg:grid-cols-2">
      <Chart
        title="Received, by state now"
        {...counts("received")}
        series={[
          count("Delivered", "text-chart-delivered", "delivered"),
          count("Waiting", "text-chart-waiting", "waiting"),
          count("Failed", "text-chart-dead", "dead"),
          ...(total("cancelled") ? [count("Cancelled", "text-chart-cancelled", "cancelled")] : []),
        ]}
      />
      <Chart
        title="Delivery time"
        note="From receipt to delivery, on a logarithmic scale"
        {...common}
        kind="lines"
        series={times}
        scale={timeScale(known)}
        format={duration}
        empty={!known.length && "Nothing with a delivery time in this period"}
      />
      <Chart
        title="Failed"
        {...counts("dead")}
        series={[count("Failed", "text-chart-dead", "dead")]}
        empty={!total("dead") && "Nothing failed in this period"}
      />
      <Chart
        title="Needed a retry"
        {...counts("retried")}
        series={[count("Needed a retry", "text-chart-median", "retried")]}
        empty={!total("retried") && "Nothing needed a retry in this period"}
      />
    </div>
  );
}

type CountKey = Exclude<keyof Bucket, "starts_at" | "success_rate" | "delivery_time_ms">;
