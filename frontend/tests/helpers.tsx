import { type QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";

import type { BootstrapData, User } from "../src/api/auth";
import { bootstrapQueryKey } from "../src/api/bootstrap";
import { ApiError, type FieldError } from "../src/api/errors";
import { createQueryClient } from "../src/api/queryClient";

export const TEST_USER = { id: "user-1", email: "cook@example.com" } as User;

export function createSignedInClient(user: User | null = TEST_USER): QueryClient {
  const client = createQueryClient();
  client.setQueryData(bootstrapQueryKey, { user } as BootstrapData);
  return client;
}

export function createWrapper(client: QueryClient) {
  return function Wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
  };
}

export function apiError(status: number, code: string, fields: FieldError[] = []): ApiError {
  return new ApiError({ status, code, message: `Message for ${code}.`, fields });
}
