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

export function isAbortError(error: unknown): boolean {
  return (error instanceof DOMException || error instanceof Error) && error.name === "AbortError";
}

export function getErrorMessage(error: unknown): string {
  if (error instanceof ApiError && error.message.trim() !== "") {
    return error.message;
  }
  return "Something went wrong. Please try again.";
}

export function formatDailyLimitMessage(now: Date = new Date()): string {
  const resetAt = new Date(
    Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate() + 1, 0, 0, 0, 0),
  );
  const timeText = new Intl.DateTimeFormat(undefined, {
    hour: "numeric",
    minute: "2-digit",
  }).format(resetAt);

  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const tomorrow = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1);
  const resetDay = new Date(resetAt.getFullYear(), resetAt.getMonth(), resetAt.getDate());

  let when: string;
  if (resetDay.getTime() === today.getTime()) {
    when = `today at ${timeText}`;
  } else if (resetDay.getTime() === tomorrow.getTime()) {
    when = `tomorrow at ${timeText}`;
  } else {
    when = new Intl.DateTimeFormat(undefined, {
      month: "short",
      day: "numeric",
      hour: "numeric",
      minute: "2-digit",
    }).format(resetAt);
  }
  return `You've reached your daily limit. You can try again ${when}.`;
}

export function getGenerationErrorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    switch (error.code) {
      case "daily_limit_reached":
        return formatDailyLimitMessage();
      case "ai_unavailable":
        return "The recipe generator is temporarily unavailable. Please try again in a minute.";
      case "ai_invalid_response":
        return "We got an unusable answer from the recipe generator. Please try again.";
      case "ai_timeout":
        return "Generating recipes took too long. Try again with fewer ingredients or try later.";
      case "network_error":
        return "Could not reach the server. Check your connection and try again.";
      case "service_unavailable":
        return "The service is temporarily unavailable. Please try again in a moment.";
      case "validation_error":
        return "Check your ingredients, preferences, and servings, then try again.";
      default:
        return getErrorMessage(error);
    }
  }
  return "Could not generate recipes. Please try again.";
}

export function isNotFoundError(error: unknown): boolean {
  return error instanceof ApiError && (error.code === "not_found" || error.status === 404);
}

export function isJobInProgressError(error: unknown): boolean {
  return error instanceof ApiError && error.code === "job_in_progress";
}

export function isRecipeInUseError(error: unknown): boolean {
  return error instanceof ApiError && error.code === "recipe_in_use";
}

function readErrorCode(error: unknown): string | null {
  if (error instanceof ApiError) {
    return error.code;
  }
  if (typeof error === "object" && error !== null && "code" in error) {
    const code = (error as { code?: unknown }).code;
    return typeof code === "string" ? code : null;
  }
  return null;
}

export function getMealPlanErrorMessage(error: unknown): string {
  const code = readErrorCode(error);
  switch (code) {
    case "daily_limit_reached":
      return formatDailyLimitMessage();
    case "ai_unavailable":
      return "The meal plan generator is temporarily unavailable. Check your inputs and try again in a minute.";
    case "ai_invalid_response":
      return "We got an unusable answer while making your meal plan. Please try again.";
    case "ai_timeout":
      return "Generating the meal plan took too long. Try again with fewer ingredients or try later.";
    case "network_error":
      return "Could not reach the server. Check your connection and try again.";
    case "service_unavailable":
      return "The meal plan service was interrupted or is temporarily unavailable. Please try again.";
    case "validation_error":
      return "Check your ingredients, preferences, and servings, then try again.";
    default:
      if (error instanceof ApiError) {
        return getErrorMessage(error);
      }
      if (typeof error === "object" && error !== null && "message" in error) {
        const message = (error as { message?: unknown }).message;
        if (typeof message === "string" && message.trim() !== "") {
          return message;
        }
      }
      return "Could not generate a meal plan. Please try again.";
  }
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
    const topField = item.field.split(".")[0] ?? item.field;
    const matchedField = knownSet.has(item.field)
      ? (item.field as TField)
      : knownSet.has(topField)
        ? (topField as TField)
        : null;
    if (matchedField !== null) {
      if (fieldErrors[matchedField] === undefined) {
        fieldErrors[matchedField] = item.message;
        matchedCount += 1;
      }
    } else {
      hasUnmatchedFieldError = true;
    }
  }

  const formError = matchedCount === 0 || hasUnmatchedFieldError ? getErrorMessage(error) : null;

  return { fieldErrors, formError };
}
