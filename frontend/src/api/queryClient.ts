import { MutationCache, QueryCache, QueryClient } from "@tanstack/react-query";

import { clearSessionOnAuthError, getBootstrapUser } from "./bootstrap";
import { ApiError } from "./errors";

type NotAuthenticatedHandler = () => void;

let notAuthenticatedHandler: NotAuthenticatedHandler | null = null;
let handlingNotAuthenticated = false;

export function setNotAuthenticatedHandler(handler: NotAuthenticatedHandler | null): void {
  notAuthenticatedHandler = handler;
}

function handleQueryOrMutationError(client: QueryClient, error: unknown): void {
  if (!(error instanceof ApiError) || error.code !== "not_authenticated") {
    return;
  }
  if (handlingNotAuthenticated || getBootstrapUser(client) === null) {
    return;
  }
  handlingNotAuthenticated = true;
  try {
    clearSessionOnAuthError(client);
    notAuthenticatedHandler?.();
  } finally {
    handlingNotAuthenticated = false;
  }
}

export function createQueryClient(): QueryClient {
  const client = new QueryClient({
    queryCache: new QueryCache({
      onError(error) {
        handleQueryOrMutationError(client, error);
      },
    }),
    mutationCache: new MutationCache({
      onError(error) {
        handleQueryOrMutationError(client, error);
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
