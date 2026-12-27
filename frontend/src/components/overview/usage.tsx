"use client";

import { ErrorAlert } from "@/components/ui/alert";
import { Time } from "@/components/ui/time";
import { type Amount, type Usage, useUsage } from "@/lib/usage";

import { COUNT, percent } from "./numbers";

const WARN_FROM = 0.8;
const WORTH_A_PERCENTAGE = 0.01;
const MEGABYTE = 1_000_000;
const MEGABYTES = new Intl.NumberFormat("en", { maximumFractionDigits: 1 });

const ALARM = "rounded border border-dead bg-dead-wash px-4 py-3 text-sm";

const megabytes = (bytes: number) => MEGABYTES.format(bytes / MEGABYTE);

/** A limit of 0 is always used up. */
const partUsed = ({ used, limit }: Amount) => (limit ? used / limit : 1);

export function UsageToday() {
  const usage = useUsage();
  const { data } = usage;
  return (
    <section aria-labelledby="usage" className="mt-10 space-y-4">
      <h2 id="usage" className="text-lg font-semibold">
        Used today
      </h2>
      <ErrorAlert error={usage.error} onRetry={() => void usage.refetch()} />
      {usage.isPending && <p role="status">Loading usage…</p>}
      {data && (
        <>
          <Notice usage={data} />
          <dl className="grid gap-6 rounded border border-line bg-paper p-6 sm:grid-cols-2">
            <Meter name="Webhooks" amount={data.events}>
              {COUNT.format(data.events.used)} of {COUNT.format(data.events.limit)}
            </Meter>
            <Meter name="Size, with headers" amount={data.bytes}>
              {megabytes(data.bytes.used)} of {megabytes(data.bytes.limit)} MB
            </Meter>
          </dl>
          <p className="text-sm text-muted">
            All endpoints together. Starts again at <Time value={data.resets_at} />.
          </p>
        </>
      )}
    </section>
  );
}

function Notice({ usage }: { usage: Usage }) {
  const highest = Math.max(partUsed(usage.events), partUsed(usage.bytes));
  const midnight = <Time value={usage.resets_at} />;
  if (highest >= 1) {
    return (
      <p role="alert" className={ALARM}>
        Today’s limit is reached. New webhooks are refused until {midnight}. They are lost unless
        the sender tries again.
      </p>
    );
  }
  // A webhook is refused if it does not fit into what is left, so this happens below 100%.
  if (usage.last_refused_at) {
    return (
      <p role="alert" className={ALARM}>
        Webhooks were refused today, most recently around <Time value={usage.last_refused_at} />,
        because they did not fit into the limit. They are lost unless the sender tries again. The
        limit starts again at {midnight}.
      </p>
    );
  }
  if (highest < WARN_FROM) return null;
  return (
    <p role="status" className="rounded border border-waiting bg-waiting-wash px-4 py-3 text-sm">
      You are close to today’s limit. Webhooks that no longer fit are refused until {midnight}.
    </p>
  );
}

type MeterProps = { name: string; amount: Amount; children: React.ReactNode };

function Meter({ name, amount, children }: MeterProps) {
  const part = partUsed(amount);
  const color = part >= 1 ? "fill-dead" : part >= WARN_FROM ? "fill-chart-waiting" : "fill-action";
  return (
    <div>
      <dt className="text-sm text-muted">{name}</dt>
      <dd className="mt-1">
        <span className="font-semibold">{children}</span>
        {part >= WORTH_A_PERCENTAGE && amount.limit > 0 && (
          <span className="ml-1 text-sm text-muted">({percent(amount.used, amount.limit)})</span>
        )}
        {/* An SVG, because the content security policy forbids style attributes. */}
        <svg aria-hidden className="mt-2 h-2 w-full overflow-hidden rounded bg-wash">
          <rect width={`${Math.min(part, 1) * 100}%`} height="100%" className={color} />
        </svg>
      </dd>
    </div>
  );
}
