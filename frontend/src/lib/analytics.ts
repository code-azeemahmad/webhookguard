"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";

import { request } from "./api";
import type { Figures, Period } from "./overview";

export type Bucket = Figures & { starts_at: string };
export type EndpointFigures = Figures & { endpoint_id: string };
export type Report = {
  period: Period;
  received_from: string;
  bucket_seconds: number;
  buckets: Bucket[];
  endpoints: EndpointFigures[];
};

export function useReport(period: Period, endpoint: string | null) {
  const query = new URLSearchParams({ period, ...(endpoint && { endpoint_id: endpoint }) });
  return useQuery({
    queryKey: ["analytics", period, endpoint],
    queryFn: () => request<Report>("GET", `/analytics/report?${query}`),
    placeholderData: keepPreviousData, // the charts stay in place while others are counted
  });
}
