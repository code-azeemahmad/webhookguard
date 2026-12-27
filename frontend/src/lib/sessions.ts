"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { request } from "./api";

export type OpenSession = { created_at: string; last_seen_at: string; current: boolean };

const ALL = ["sessions"] as const;

export function useSessions() {
  return useQuery({ queryKey: ALL, queryFn: () => request<OpenSession[]>("GET", "/auth/sessions") });
}

export function useEndOtherSessions() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: () => request<{ ended: number }>("POST", "/auth/sessions/end-others"),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ALL });
    },
  });
}
