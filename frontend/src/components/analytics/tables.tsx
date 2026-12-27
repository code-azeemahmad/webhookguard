import Link from "next/link";
import type { ReactNode } from "react";

import { addressOf } from "@/components/events/filters";
import { duration } from "@/components/events/wording";
import { COUNT, share, successRate } from "@/components/overview/numbers";
import type { Bucket, EndpointFigures } from "@/lib/analytics";
import type { Figures } from "@/lib/overview";

const CELL = "px-3 py-2.5";
const NUMBER = `${CELL} text-right tabular-nums whitespace-nowrap`;
const LINK = "underline decoration-line underline-offset-4 hover:decoration-ink";
const COUNTS = ["Received", "Delivered", "Failed"];
const OUTCOME = ["Success rate", "Needed a retry", "Median time", "95% within"];

type TableProps = { first: string; counts: string[]; children: ReactNode };

function Table({ first, counts, children }: TableProps) {
  return (
    <div className="overflow-x-auto rounded border border-line bg-paper">
      <table className="w-full text-left text-sm">
        <thead className="border-b border-line text-muted">
          <tr>
            <th scope="col" className={`${CELL} font-medium`}>
              {first}
            </th>
            {[...counts, ...OUTCOME].map((name) => (
              <th key={name} scope="col" className={`${NUMBER} font-medium`}>
                {name}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="divide-y divide-line">{children}</tbody>
      </table>
    </div>
  );
}

function Outcome({ figures }: { figures: Figures }) {
  const { received, retried, delivery_time_ms: time } = figures;
  return (
    <>
      <td className={NUMBER}>{successRate(figures)}</td>
      <td className={NUMBER}>
        {COUNT.format(retried)}
        {retried > 0 && <span className="text-muted"> ({share(retried, received)})</span>}
      </td>
      <td className={NUMBER}>{time ? duration(time.median) : "–"}</td>
      <td className={NUMBER}>{time ? duration(time.p95) : "–"}</td>
    </>
  );
}

type EndpointTableProps = {
  rows: EndpointFigures[];
  since: string;
  nameOf: (id: string) => string;
};

export function EndpointTable({ rows, since, nameOf }: EndpointTableProps) {
  return (
    <Table first="Endpoint" counts={COUNTS}>
      {rows.map((row) => {
        const events = { received_from: since, endpoint_id: row.endpoint_id };
        return (
          <tr key={row.endpoint_id}>
            <th scope="row" className={`${CELL} min-w-40 font-medium break-words`}>
              {nameOf(row.endpoint_id)}
            </th>
            <td className={NUMBER}>
              <Link href={addressOf(events)} className={LINK}>
                {COUNT.format(row.received)}
              </Link>
            </td>
            <td className={NUMBER}>{COUNT.format(row.delivered)}</td>
            <td className={NUMBER}>
              <Link href={addressOf({ ...events, status: "dead" })} className={LINK}>
                {COUNT.format(row.dead)}
              </Link>
            </td>
            <Outcome figures={row} />
          </tr>
        );
      })}
    </Table>
  );
}

/** The values of the charts. */
export function BucketTable({ rows, parts }: { rows: Bucket[]; parts: string[] }) {
  return (
    <Table first="Received between" counts={[...COUNTS, "Waiting", "Cancelled"]}>
      {rows.map((row, index) => (
        <tr key={row.starts_at}>
          <th scope="row" className={`${CELL} font-normal whitespace-nowrap tabular-nums`}>
            {parts[index]}
          </th>
          <td className={NUMBER}>{COUNT.format(row.received)}</td>
          <td className={NUMBER}>{COUNT.format(row.delivered)}</td>
          <td className={NUMBER}>{COUNT.format(row.dead)}</td>
          <td className={NUMBER}>{COUNT.format(row.waiting)}</td>
          <td className={NUMBER}>{COUNT.format(row.cancelled)}</td>
          <Outcome figures={row} />
        </tr>
      ))}
    </Table>
  );
}
