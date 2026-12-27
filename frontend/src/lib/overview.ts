"use client";

import { useQuery } from "@tanstack/react-query";

import { request } from "./api";

export const PERIODS = ["24h", "7d", "30d"] as const;
export type Period = (typeof PERIODS)[number];

export type Overview = {
  period: Period;
  received_from: string;
  received: number;
  delivered: number;
  dead: number;
  waiting: number;
  cancelled: number;
  success_rate: number | null;
  delivery_time_ms: { median: number; p95: number } | null;
};

export function useOverview(period: Period) {
  return useQuery({
    queryKey: ["overview", period],
    queryFn: () => request<Overview>("GET", `/analytics/overview?period=${period}`),
  });
}
