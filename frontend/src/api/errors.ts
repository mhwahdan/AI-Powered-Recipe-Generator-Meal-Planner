import type { components } from "./schema";

export type FieldError = components["schemas"]["FieldError"];
export type ErrorBody = components["schemas"]["Error"];

export interface ApiErrorOptions {
  status: number;
  code: string;
  message: string;
  fields: FieldError[];
  cause?: unknown;
}

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly fields: FieldError[];

  constructor({ status, code, message, fields, cause }: ApiErrorOptions) {
    super(message, cause !== undefined ? { cause } : undefined);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.fields = fields;
  }
}

function isFieldError(value: unknown): value is FieldError {
  if (typeof value !== "object" || value === null) {
    return false;
  }
  const candidate = value as Record<string, unknown>;
  return typeof candidate.field === "string" && typeof candidate.message === "string";
}

function parseErrorBody(raw: unknown): ErrorBody | null {
  if (typeof raw !== "object" || raw === null) {
    return null;
  }
  const candidate = raw as Record<string, unknown>;
  if (
    typeof candidate.code !== "string" ||
    typeof candidate.message !== "string" ||
    !Array.isArray(candidate.fields) ||
    !candidate.fields.every(isFieldError)
  ) {
    return null;
  }
  return {
    code: candidate.code,
    message: candidate.message,
    fields: candidate.fields,
  };
}

export function toApiErrorFromResponse(status: number, bodyText: string): ApiError {
  const trimmed = bodyText.trim();
  if (trimmed !== "") {
    try {
      const parsed = parseErrorBody(JSON.parse(trimmed));
      if (parsed !== null) {
        return new ApiError({
          status,
          code: parsed.code,
          message: parsed.message,
          fields: parsed.fields,
        });
      }
    } catch {
      // Fall through to the generic error below when the body isn't valid JSON.
    }
  }

  if (status === 502 || status === 503 || status === 504) {
    return new ApiError({
      status,
      code: "service_unavailable",
      message: "The service is temporarily unavailable.",
      fields: [],
    });
  }

  return new ApiError({
    status,
    code: status >= 500 ? "internal_error" : "unexpected_error",
    message: "Something went wrong. Please try again.",
    fields: [],
  });
}

export function toInvalidResponseError(status: number, empty: boolean): ApiError {
  return new ApiError({
    status,
    code: "invalid_response",
    message: empty
      ? "The server returned an empty response."
      : "The server returned an unreadable response.",
    fields: [],
  });
}

export function toNetworkApiError(cause: unknown): ApiError {
  return new ApiError({
    status: 0,
    code: "network_error",
    message: "Could not reach the server. Check your connection and try again.",
    fields: [],
    cause,
  });
}
