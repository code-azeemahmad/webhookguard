"use client";

import { type QueryClient, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { isNotAuthenticated, request } from "./api";

export type User = { id: string; email: string; created_at: string };
export type Credentials = { email: string; password: string; end_other_sessions?: boolean };

export const SESSION_KEY = ["session"] as const;

/** Everything else in the cache belongs to the account that was signed in. */
function forgetAccount(client: QueryClient): void {
  client.removeQueries({ predicate: (query) => query.queryKey[0] !== SESSION_KEY[0] });
}

export function setSession(client: QueryClient, user: User | null): void {
  forgetAccount(client);
  client.setQueryData(SESSION_KEY, user);
}

/** `data` is the signed-in user, or null if nobody is signed in. */
export function useSession() {
  return useQuery({
    queryKey: SESSION_KEY,
    queryFn: async ({ client }): Promise<User | null> => {
      const user = await currentUser();
      // Another tab may have changed the account: tabs share the cookie.
      if (client.getQueryData<User | null>(SESSION_KEY)?.id !== user?.id) forgetAccount(client);
      return user;
    },
  });
}

async function currentUser(): Promise<User | null> {
  try {
    return await request<User>("GET", "/auth/me");
  } catch (error) {
    if (isNotAuthenticated(error)) return null;
    throw error;
  }
}

export function useSignIn() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (credentials: Credentials) => request<User>("POST", "/auth/login", credentials),
    gcTime: 0, // do not keep the password
    onSuccess: (user) => setSession(client, user),
  });
}

/**
 * Creates the account, then signs in: registration alone starts no session. Gives null if only
 * the second part failed. Trying the whole again would then say that the account exists.
 */
export function useRegister() {
  const signIn = useSignIn();
  return useMutation({
    mutationFn: async (credentials: Credentials): Promise<User | null> => {
      await request<User>("POST", "/auth/register", credentials);
      return signIn.mutateAsync(credentials).catch(() => null);
    },
    gcTime: 0,
  });
}

export function useSignOut() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: () => request<null>("POST", "/auth/logout"),
    onSuccess: () => setSession(client, null),
  });
}
