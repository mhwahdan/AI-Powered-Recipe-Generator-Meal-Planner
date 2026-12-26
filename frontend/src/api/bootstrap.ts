import { type QueryClient, queryOptions, useQuery } from "@tanstack/react-query";

import { type BootstrapData, fetchBootstrap, type User } from "./auth";

export const bootstrapQueryKey = ["bootstrap"] as const;

export const bootstrapQueryOptions = queryOptions({
  queryKey: bootstrapQueryKey,
  // Ignore TanStack Query's AbortSignal so React StrictMode's simulated unmount
  // does not abort the first request and trigger a second /bff/bootstrap fetch.
  queryFn: () => fetchBootstrap(),
  staleTime: Infinity,
  gcTime: Infinity,
  refetchOnWindowFocus: false,
  refetchOnReconnect: false,
  refetchOnMount: false,
  retry: false,
});

export function useBootstrapQuery() {
  return useQuery(bootstrapQueryOptions);
}

export function setBootstrapUser(client: QueryClient, user: User | null): void {
  client.setQueryData<BootstrapData>(bootstrapQueryKey, (current) =>
    current ? { ...current, user } : current,
  );
}
