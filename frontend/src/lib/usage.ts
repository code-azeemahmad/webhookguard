"use client";

import { useQuery } from "@tanstack/react-query";

import { request } from "./api";

export type Amount = { used: number; limit: number };
export type Usage = { day: string; resets_at: string; events: Amount; bytes: Amount };

export function useUsage() {
  return useQuery({ queryKey: ["usage"], queryFn: () => request<Usage>("GET", "/usage") });
}
