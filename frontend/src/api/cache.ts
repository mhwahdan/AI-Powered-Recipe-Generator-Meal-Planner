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
