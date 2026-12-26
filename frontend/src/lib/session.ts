"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { isNotAuthenticated, request } from "./api";

export type User = { id: string; email: string; created_at: string };
export type Credentials = { email: string; password: string };

export const SESSION_KEY = ["session"] as const;

/** `data` is the signed-in user, or null if nobody is signed in. */
export function useSession() {
  return useQuery({
    queryKey: SESSION_KEY,
    queryFn: async (): Promise<User | null> => {
      try {
        return await request<User>("GET", "/auth/me");
      } catch (error) {
        if (isNotAuthenticated(error)) return null;
        throw error;
      }
    },
  });
}

export function useSignIn() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (credentials: Credentials) => request<User>("POST", "/auth/login", credentials),
    onSuccess: (user) => {
      client.clear(); // nothing of an earlier account may stay
      client.setQueryData(SESSION_KEY, user);
    },
  });
}

/** Creates the account, then signs in: registration alone starts no session. */
export function useRegister() {
  const signIn = useSignIn();
  return useMutation({
    mutationFn: async (credentials: Credentials) => {
      await request<User>("POST", "/auth/register", credentials);
      return signIn.mutateAsync(credentials);
    },
  });
}

export function useSignOut() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: () => request<null>("POST", "/auth/logout"),
    onSuccess: () => {
      client.clear();
      client.setQueryData(SESSION_KEY, null);
    },
  });
}
