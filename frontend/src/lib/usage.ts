"use client";

import { useQuery } from "@tanstack/react-query";

import { request } from "./api";

export type Amount = { used: number; limit: number };
export type Usage = {
  day: string;
  resets_at: string;
  events: Amount;
  bytes: Amount;
  last_refused_at: string | null;
};

const POLL_EMPTY_MS = 10_000;

export function useUsage() {
  return useQuery({
    queryKey: ["usage"],
    queryFn: () => request<Usage>("GET", "/usage"),
    refetchInterval: ({ state }) => {
      if (!state.data) return false;
      // Someone with nothing sent today may be waiting for a first webhook.
      if (state.data.events.used === 0) return POLL_EMPTY_MS;
      // The numbers are void at midnight. Not at once again if this clock is ahead of the server's.
      return Math.max(Date.parse(state.data.resets_at) - Date.now(), POLL_EMPTY_MS);
    },
  });
}
