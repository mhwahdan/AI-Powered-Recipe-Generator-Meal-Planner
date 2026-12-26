import type { components } from "./schema";

export type FieldError = components["schemas"]["FieldError"];
export type ErrorBody = components["schemas"]["Error"];

export const SERVICE_UNAVAILABLE_MESSAGE =
  "The service is temporarily unavailable. Please try again.";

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

  if (status === 429) {
    return new ApiError({
      status,
      code: "too_many_requests",
      message: "Too many attempts. Please wait a moment and try again.",
      fields: [],
    });
  }

  if (status === 502 || status === 503 || status === 504) {
    return new ApiError({
      status,
      code: "service_unavailable",
      message: SERVICE_UNAVAILABLE_MESSAGE,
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

export function getErrorMessage(error: unknown): string {
  if (error instanceof ApiError && error.message.trim() !== "") {
    return error.message;
  }
  return "Something went wrong. Please try again.";
}

export interface ExtractedFormErrors<TField extends string> {
  fieldErrors: Partial<Record<TField, string>>;
  formError: string | null;
}

export function extractFormErrors<TField extends string>(
  error: unknown,
  knownFields: readonly TField[],
): ExtractedFormErrors<TField> {
  if (!(error instanceof ApiError)) {
    return { fieldErrors: {}, formError: getErrorMessage(error) };
  }

  const knownSet = new Set<string>(knownFields);
  const fieldErrors: Partial<Record<TField, string>> = {};
  let hasUnmatchedFieldError = false;
  let matchedCount = 0;

  for (const item of error.fields) {
    if (knownSet.has(item.field)) {
      const field = item.field as TField;
      if (fieldErrors[field] === undefined) {
        fieldErrors[field] = item.message;
        matchedCount += 1;
      }
    } else {
      hasUnmatchedFieldError = true;
    }
  }

  const formError = matchedCount === 0 || hasUnmatchedFieldError ? getErrorMessage(error) : null;

  return { fieldErrors, formError };
}
