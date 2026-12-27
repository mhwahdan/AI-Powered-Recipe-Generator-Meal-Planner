import createClient, { type Middleware } from "openapi-fetch";

import {
  ApiError,
  toApiErrorFromResponse,
  toInvalidResponseError,
  toNetworkApiError,
} from "./errors";
import type { paths } from "./schema";

const errorMiddleware: Middleware = {
  onRequest({ request }) {
    const pathname = new URL(request.url, "http://localhost").pathname;
    if (pathname !== "/bff" && !pathname.startsWith("/bff/")) {
      throw new ApiError({
        status: 0,
        code: "invalid_request",
        message: "Only /bff requests are allowed.",
        fields: [],
      });
    }
    return undefined;
  },

  async onResponse({ request, response, options }) {
    if (!response.ok) {
      const text = await response.text().catch(() => "");
      throw toApiErrorFromResponse(response.status, text);
    }

    if (
      response.status === 204 ||
      response.status === 205 ||
      request.method.toUpperCase() === "HEAD" ||
      options.parseAs !== "json"
    ) {
      return undefined;
    }

    const text = await response
      .clone()
      .text()
      .catch(() => "");
    if (text.trim() === "") {
      throw toInvalidResponseError(response.status, true);
    }
    try {
      JSON.parse(text);
    } catch {
      throw toInvalidResponseError(response.status, false);
    }
    return undefined;
  },

  onError({ error }) {
    if (error instanceof ApiError) {
      return error;
    }
    if ((error instanceof DOMException || error instanceof Error) && error.name === "AbortError") {
      return error;
    }
    return toNetworkApiError(error);
  },
};

export function createBffClient(options?: Parameters<typeof createClient<paths>>[0]) {
  const client = createClient<paths>({
    baseUrl: "",
    credentials: "same-origin",
    ...options,
  });
  client.use(errorMiddleware);
  return client;
}

export const bffClient = createBffClient();
