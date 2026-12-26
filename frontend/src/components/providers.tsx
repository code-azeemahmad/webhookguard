"use client";

import { QueryCache, MutationCache, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { type ReactNode, useState } from "react";

import { ApiError, isNotAuthenticated } from "@/lib/api";
import { SESSION_KEY } from "@/lib/session";

const CLIENT_ERROR = 400;
const SERVER_ERROR = 500;
const MAX_RETRIES = 2;

export function createQueryClient(): QueryClient {
  // A session can end during any request. Forgetting the user makes the shell show the sign-in.
  const onError = (error: unknown) => {
    if (isNotAuthenticated(error)) client.setQueryData(SESSION_KEY, null);
  };
  const client = new QueryClient({
    queryCache: new QueryCache({ onError }),
    mutationCache: new MutationCache({ onError }),
    defaultOptions: {
      queries: {
        staleTime: 5_000,
        // Repeating a refused request changes nothing, and counts against the rate limit.
        retry: (count, error) => {
          const refused =
            error instanceof ApiError &&
            error.status >= CLIENT_ERROR &&
            error.status < SERVER_ERROR;
          return !refused && count < MAX_RETRIES;
        },
      },
    },
  });
  return client;
}

export function Providers({ children }: { children: ReactNode }) {
  const [client] = useState(createQueryClient);
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}
