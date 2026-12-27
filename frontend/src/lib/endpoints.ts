"use client";

import { type QueryClient, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { request } from "./api";

export const DEDUPE_STRATEGIES = ["none", "stripe", "github", "shopify", "header"] as const;
export type DedupeStrategy = (typeof DEDUPE_STRATEGIES)[number];
export const PROVIDERS = ["stripe", "github", "shopify"] as const;
export type Provider = (typeof PROVIDERS)[number];

export type Signing = {
  enabled: boolean;
  secret_created_at: string | null;
  old_secret_expires_at: string | null;
};
export type Verification = Signing & {
  provider: Provider | null;
  last_rejected_at: string | null;
  last_rejection_reason: "missing" | "invalid" | "expired" | null;
};
export type Endpoint = {
  id: string;
  name: string;
  destination_url: string;
  capture_token_prefix: string;
  max_attempts: number;
  timeout_seconds: number;
  dedupe_strategy: DedupeStrategy;
  dedupe_header: string | null;
  hidden_fields: string[];
  status: "active" | "paused";
  paused_at: string | null;
  created_at: string;
  updated_at: string;
  signing: Signing;
  verification: Verification;
};
export type EndpointSettings = {
  name: string;
  destination_url: string;
  max_attempts?: number;
  timeout_seconds?: number;
  dedupe_strategy: DedupeStrategy;
  dedupe_header?: string;
  hidden_fields: string[];
};
type IssuedEndpoint = Endpoint & { capture_token: string; capture_url: string };

const ALL = ["endpoints"] as const;
const one = (id: string) => ["endpoints", id] as const;
const path = (id: string, action = "") => `/endpoints/${encodeURIComponent(id)}${action}`;

/**
 * Keeps an endpoint for the other pages, without its capture address: that is a credential,
 * shown once by the component that asked for it.
 */
function remember(client: QueryClient, endpoint: Endpoint | IssuedEndpoint): void {
  const kept: Partial<IssuedEndpoint> = { ...endpoint };
  delete kept.capture_token;
  delete kept.capture_url;
  client.setQueryData(one(endpoint.id), kept);
  // The entry just set, too: an older answer may still be on its way and would replace it.
  void client.invalidateQueries({ queryKey: ALL });
}

export function useEndpoints() {
  return useQuery({ queryKey: ALL, queryFn: () => request<Endpoint[]>("GET", "/endpoints") });
}

export function useEndpoint(id: string) {
  return useQuery({ queryKey: one(id), queryFn: () => request<Endpoint>("GET", path(id)) });
}

export function useCreateEndpoint() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (settings: EndpointSettings) =>
      request<IssuedEndpoint>("POST", "/endpoints", settings),
    gcTime: 0, // the answer holds the capture address
    onSuccess: (issued) => remember(client, issued),
  });
}

export function useUpdateEndpoint(id: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (changes: Partial<EndpointSettings>) =>
      request<Endpoint>("PATCH", path(id), changes),
    onSuccess: (endpoint) => remember(client, endpoint),
  });
}

export function useSetPaused(id: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (paused: boolean) =>
      request<Endpoint>("POST", path(id, paused ? "/pause" : "/resume")),
    onSuccess: (endpoint) => remember(client, endpoint),
  });
}

export function useReplaceCaptureUrl(id: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: () => request<IssuedEndpoint>("POST", path(id, "/rotate-token")),
    gcTime: 0,
    onSuccess: (issued) => remember(client, issued),
  });
}

export function useDeleteEndpoint(id: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: () => request<null>("DELETE", path(id)),
    // The endpoint's own entry stays until its page is left, or that page would ask for it again.
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ALL, exact: true });
    },
  });
}

/** For changes whose answer is not the whole endpoint. */
function useSecretChange<Input, Output>(change: (input: Input) => Promise<Output>) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: change,
    gcTime: 0,
    // Not returned: the caller would get the new secret only once the refresh is done.
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ALL });
    },
  });
}

export function useCreateSigningSecret(id: string) {
  return useSecretChange((expireOldNow: boolean) =>
    request<{ signing_secret: string; signing: Signing }>("POST", path(id, "/signing-secret"), {
      expire_old_now: expireOldNow,
    }),
  );
}

export function useStopSigning(id: string) {
  return useSecretChange(() => request<null>("DELETE", path(id, "/signing-secret")));
}

export type VerificationSettings = { provider: Provider; secret: string; expire_old_now: boolean };

export function useConfigureVerification(id: string) {
  return useSecretChange((settings: VerificationSettings) =>
    request<Verification>("PUT", path(id, "/signature-verification"), settings),
  );
}

export function useStopVerification(id: string) {
  return useSecretChange(() => request<null>("DELETE", path(id, "/signature-verification")));
}
