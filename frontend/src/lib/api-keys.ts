"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { request } from "./api";

export type ApiKey = {
  id: string;
  name: string;
  key_prefix: string;
  created_at: string;
  expires_at: string | null;
  last_used_at: string | null;
};
export type NewApiKey = { name: string; expires_in_days: number | null };

const ALL = ["api-keys"] as const;

export function useApiKeys() {
  return useQuery({ queryKey: ALL, queryFn: () => request<ApiKey[]>("GET", "/api-keys") });
}

export function useCreateApiKey() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (settings: NewApiKey) =>
      request<ApiKey & { key: string }>("POST", "/api-keys", settings),
    gcTime: 0, // the answer holds the key
    // Not returned: the caller shows the key without waiting for the list.
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ALL });
    },
  });
}

export function useRevokeApiKey() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => request<null>("DELETE", `/api-keys/${encodeURIComponent(id)}`),
    // Also after a refusal: the key may already be gone.
    onSettled: () => {
      void client.invalidateQueries({ queryKey: ALL });
    },
  });
}
