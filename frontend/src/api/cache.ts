import type { QueryClient } from "@tanstack/react-query";

import { getBootstrapUser } from "./bootstrap";

export function isSameSignedInUser(client: QueryClient, userId: string | null): boolean {
  return userId !== null && getBootstrapUser(client)?.id === userId;
}

export function refreshQueryPrefix(client: QueryClient, queryKey: readonly unknown[]): void {
  if (getBootstrapUser(client) === null) {
    return;
  }
  client.removeQueries({ queryKey, type: "inactive" });
  void client.invalidateQueries({ queryKey, refetchType: "active" });
}

// Form values and unsaved results live in the query cache, so everything that ends a session
// clears them too, and another user of the same browser never sees them (KEEP-02).
export const draftKeyPrefix = ["draft"] as const;

export function getDraft<T>(client: QueryClient, name: string): T | undefined {
  return client.getQueryData<T>([...draftKeyPrefix, name]);
}

export function setDraft(client: QueryClient, name: string, value: unknown): void {
  if (getBootstrapUser(client) !== null) {
    client.setQueryData([...draftKeyPrefix, name], value);
  }
}

/** Forget that a generated recipe was saved, so it can be saved again after a delete. */
export function forgetSavedDraft(client: QueryClient, recipeId: string): void {
  client.removeQueries({
    queryKey: draftKeyPrefix,
    predicate: (query) => query.state.data === recipeId,
  });
}
