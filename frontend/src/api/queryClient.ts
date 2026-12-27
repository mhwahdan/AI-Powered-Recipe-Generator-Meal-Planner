import { MutationCache, QueryCache, QueryClient } from "@tanstack/react-query";

import { clearSessionOnAuthError, getBootstrapUser } from "./bootstrap";
import { ApiError } from "./errors";

type NotAuthenticatedHandler = () => void;

let notAuthenticatedHandler: NotAuthenticatedHandler | null = null;
let handlingNotAuthenticated = false;

export function setNotAuthenticatedHandler(handler: NotAuthenticatedHandler | null): void {
  notAuthenticatedHandler = handler;
}

export function handleNotAuthenticatedError(client: QueryClient, error: unknown): boolean {
  if (!(error instanceof ApiError) || error.code !== "not_authenticated") {
    return false;
  }
  if (handlingNotAuthenticated || getBootstrapUser(client) === null) {
    return false;
  }
  handlingNotAuthenticated = true;
  try {
    clearSessionOnAuthError(client);
    notAuthenticatedHandler?.();
  } finally {
    handlingNotAuthenticated = false;
  }
  return true;
}

export function createQueryClient(): QueryClient {
  const client = new QueryClient({
    queryCache: new QueryCache({
      onError(error) {
        handleNotAuthenticatedError(client, error);
      },
    }),
    mutationCache: new MutationCache({
      onError(error) {
        handleNotAuthenticatedError(client, error);
      },
    }),
    defaultOptions: {
      queries: {
        retry: false,
        refetchOnWindowFocus: false,
      },
    },
  });
  return client;
}

export const queryClient = createQueryClient();
