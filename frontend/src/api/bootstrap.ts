import { type QueryClient, queryOptions, useQuery } from "@tanstack/react-query";

import { type BootstrapData, fetchBootstrap, type User } from "./auth";

export const bootstrapQueryKey = ["bootstrap"] as const;

let signedOutRedirect = false;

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

export function isSignedOutRedirect(): boolean {
  return signedOutRedirect;
}

export function clearSignedOutRedirect(): void {
  signedOutRedirect = false;
}

export function getBootstrapUser(client: QueryClient): User | null {
  return client.getQueryData<BootstrapData>(bootstrapQueryKey)?.user ?? null;
}

function setBootstrapUser(client: QueryClient, user: User | null): void {
  client.setQueryData<BootstrapData>(bootstrapQueryKey, (current) =>
    current ? { ...current, user } : current,
  );
}

function isBootstrapQueryKey(queryKey: readonly unknown[]): boolean {
  return queryKey[0] === bootstrapQueryKey[0];
}

export function clearNonBootstrapCache(client: QueryClient): void {
  const predicate = (query: { queryKey: readonly unknown[] }) =>
    !isBootstrapQueryKey(query.queryKey);
  void client.cancelQueries({ predicate });
  client.removeQueries({ predicate });

  const mutationCache = client.getMutationCache();
  for (const mutation of mutationCache.getAll()) {
    if (mutation.state.status !== "pending") {
      mutationCache.remove(mutation);
    }
  }
}

export function completeSignInCache(client: QueryClient, user: User): void {
  signedOutRedirect = false;
  clearNonBootstrapCache(client);
  setBootstrapUser(client, user);
}

export function clearSessionAfterLogout(client: QueryClient): void {
  signedOutRedirect = true;
  setBootstrapUser(client, null);
  clearNonBootstrapCache(client);
}

export function clearSessionOnAuthError(client: QueryClient): void {
  signedOutRedirect = false;
  setBootstrapUser(client, null);
  clearNonBootstrapCache(client);
}
