"use client";

import Link from "next/link";

import { ErrorAlert } from "@/components/ui/alert";
import { buttonStyle } from "@/components/ui/button";
import { type Endpoint, useEndpoints } from "@/lib/endpoints";

import { EndpointStatus } from "./status";

export function EndpointList() {
  const endpoints = useEndpoints();
  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-2xl font-semibold">Endpoints</h1>
        <Link href="/endpoints/new" className={buttonStyle()}>
          Create endpoint
        </Link>
      </div>
      <div className="mt-6 space-y-4">
        <ErrorAlert error={endpoints.error} onRetry={() => void endpoints.refetch()} />
        {endpoints.isPending && <p role="status">Loading endpoints…</p>}
        {endpoints.data?.length === 0 && <Empty />}
        {!!endpoints.data?.length && <Table endpoints={endpoints.data} />}
      </div>
    </>
  );
}

function Empty() {
  return (
    <div className="max-w-xl space-y-2">
      <p className="font-medium">You have no endpoints yet.</p>
      <p className="text-muted">
        An endpoint gives you an address to enter at Stripe, GitHub, Shopify or any other sender.
        WebhookGuard stores what arrives there and delivers it to your server.
      </p>
    </div>
  );
}

function Table({ endpoints }: { endpoints: Endpoint[] }) {
  return (
    <div className="overflow-x-auto rounded border border-line bg-paper">
      <table className="w-full text-left text-sm">
        <thead className="border-b border-line text-muted">
          <tr>
            <th scope="col" className="px-4 py-3 font-medium">
              Name
            </th>
            <th scope="col" className="px-4 py-3 font-medium">
              Status
            </th>
            <th scope="col" className="px-4 py-3 font-medium">
              Destination
            </th>
          </tr>
        </thead>
        <tbody className="divide-y divide-line">
          {endpoints.map((endpoint) => (
            <tr key={endpoint.id}>
              <th scope="row" className="px-4 py-3 font-medium">
                <Link href={`/endpoints/${endpoint.id}`} className="text-action underline">
                  {endpoint.name}
                </Link>
              </th>
              <td className="px-4 py-3 whitespace-nowrap">
                <EndpointStatus status={endpoint.status} />
              </td>
              <td className="px-4 py-3 break-all">{destinationHost(endpoint.destination_url)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** Paths and queries of destinations can hold secrets, so a list does not show them. */
function destinationHost(url: string): string {
  return URL.canParse(url) ? new URL(url).host : "";
}
