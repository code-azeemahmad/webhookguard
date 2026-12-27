"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { request } from "./api";
import { SESSION_KEY } from "./session";

export type OpenSession = { created_at: string; last_seen_at: string; current: boolean };

/** The API lists no more than this; ending is not limited. */
export const MAX_LISTED = 100;

const ALL = ["sessions"] as const;

export function useSessions() {
  return useQuery({ queryKey: ALL, queryFn: () => request<OpenSession[]>("GET", "/auth/sessions") });
}

export function useEndOtherSessions() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: () => request<{ ended: number }>("POST", "/auth/sessions/end-others"),
    // Also after a failure: the sessions may have ended although the answer was lost.
    onSettled: () => {
      void client.invalidateQueries({ queryKey: ALL });
    },
  });
}

export type PasswordChange = { current_password: string; new_password: string };

export function useChangePassword() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (change: PasswordChange) => request<null>("POST", "/auth/password", change),
    gcTime: 0, // do not keep the passwords
    onSettled: () => {
      void client.invalidateQueries({ queryKey: ALL });
      // This browser has a new session. A request that was still on its way with the old one may
      // have been refused, and that looks like having been signed out.
      void client.invalidateQueries({ queryKey: SESSION_KEY });
    },
  });
}
