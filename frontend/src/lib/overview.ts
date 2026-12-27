"use client";

import { useQuery } from "@tanstack/react-query";

import { request } from "./api";

const POLL_EMPTY_MS = 10_000;

export const PERIODS = ["24h", "7d", "30d"] as const;
export type Period = (typeof PERIODS)[number];

export type Figures = {
  received: number;
  delivered: number;
  dead: number;
  waiting: number;
  cancelled: number;
  retried: number;
  success_rate: number | null;
  delivery_time_ms: { median: number; p95: number } | null;
};
export type Overview = Figures & { period: Period; received_from: string };

export function useOverview(period: Period) {
  return useQuery({
    queryKey: ["overview", period],
    queryFn: () => request<Overview>("GET", `/analytics/overview?period=${period}`),
    // Like the latest events: someone new is waiting for a first webhook.
    refetchInterval: ({ state }) => (state.data?.received === 0 ? POLL_EMPTY_MS : false),
  });
}
