"use client";

import {
  type InfiniteData,
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";

import { useEffect, useRef } from "react";

import { type Page, request, requestPage } from "./api";

export const EVENT_STATUSES = [
  "pending",
  "processing",
  "retry_scheduled",
  "delivered",
  "dead",
  "cancelled",
] as const;
export type EventStatus = (typeof EVENT_STATUSES)[number];

export type Event = {
  id: string;
  endpoint_id: string;
  status: EventStatus;
  generation: number;
  attempt_count: number;
  next_attempt_at: string | null;
  last_error: string | null;
  signature_verified: boolean;
  received_at: string;
  delivered_at: string | null;
};
export type Header = [name: string, value: string];
export type EventDetail = Event & {
  method: string;
  content_type: string | null;
  request: {
    query_string: string;
    headers: Header[];
    body: { encoding: "utf-8" | "base64"; content: string; size: number; truncated: boolean };
  } | null;
};
export type Attempt = {
  id: string;
  generation: number;
  attempt_number: number;
  status: "started" | "succeeded" | "failed" | "lost" | "not_sent";
  http_status_code: number | null;
  duration_ms: number | null;
  error_type: string | null;
  started_at: string;
  completed_at: string | null;
  response: { headers: Header[]; body_excerpt: string | null } | null;
};
export type EventFilters = {
  status?: EventStatus;
  endpoint_id?: string;
  received_from?: string;
  received_to?: string;
};

const ALL = ["events"] as const;
const POLL_MS = 5_000;
const POLL_EMPTY_MS = 10_000;
const MAX_PAGE = "100";
const UNFINISHED: readonly EventStatus[] = ["pending", "processing", "retry_scheduled"];
const path = (id: string, action = "") => `/events/${encodeURIComponent(id)}${action}`;

export const isUnfinished = (event: Event) => UNFINISHED.includes(event.status);
const items = <T>(data: InfiniteData<Page<T>>) => data.pages.flatMap((page) => page.items);

function query(params: Record<string, string | null | undefined>): string {
  const set = Object.entries(params).filter((entry): entry is [string, string] => !!entry[1]);
  return set.length ? `?${new URLSearchParams(set)}` : "";
}

export function useEvents(filters: EventFilters) {
  return useInfiniteQuery({
    queryKey: [...ALL, "list", filters],
    queryFn: ({ pageParam }) =>
      requestPage<Event>(`/events${query({ ...filters, cursor: pageParam })}`),
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.nextCursor,
    select: items,
    // Someone with no events yet has just sent a first one and is waiting for it.
    refetchInterval: ({ state }) => (state.data?.pages[0]?.items.length === 0 ? POLL_EMPTY_MS : false),
  });
}

/** The newest few, whatever their state. */
export function useRecentEvents() {
  return useQuery({
    queryKey: [...ALL, "recent"],
    queryFn: async () => (await requestPage<Event>("/events?limit=5")).items,
    refetchInterval: ({ state }) => (state.data?.length === 0 ? POLL_EMPTY_MS : false),
  });
}

export function useEvent(id: string) {
  return useQuery({
    queryKey: [...ALL, "one", id],
    queryFn: () => request<EventDetail>("GET", path(id)),
    refetchInterval: ({ state }) => (state.data && isUnfinished(state.data) ? POLL_MS : false),
  });
}

/** Asks again whenever `event` has changed, since its attempts then have too. */
export function useAttempts(event: Event) {
  const { id, status, generation, attempt_count, next_attempt_at, last_error } = event;
  const attempts = useInfiniteQuery({
    queryKey: [...ALL, "attempts", id],
    queryFn: ({ pageParam }) =>
      requestPage<Attempt>(path(id, `/attempts${query({ limit: MAX_PAGE, cursor: pageParam })}`)),
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.nextCursor,
    select: items,
  });

  const { refetch } = attempts;
  const state = [status, generation, attempt_count, next_attempt_at, last_error].join();
  const known = useRef(state);
  useEffect(() => {
    if (known.current === state) return;
    known.current = state;
    void refetch();
  }, [state, refetch]);
  return attempts;
}

export function useReplay(id: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: () => request<Pick<Event, "id" | "status">>("POST", path(id, "/replay")),
    // Also after a refusal: "still in progress" means that this page is out of date.
    onSettled: () => {
      void client.invalidateQueries({ queryKey: ALL });
      void client.invalidateQueries({ queryKey: ["overview"] });
    },
  });
}
