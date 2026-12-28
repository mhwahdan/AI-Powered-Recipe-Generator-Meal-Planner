import { describe, expect, it } from "vitest";

import {
  SERVICE_UNAVAILABLE_MESSAGE,
  extractFormErrors,
  formatDailyLimitMessage,
  getErrorMessage,
  getGenerationErrorMessage,
  getMealPlanErrorMessage,
  isNotFoundError,
  toApiErrorFromResponse,
} from "../src/api/errors";
import { apiError } from "./helpers";

describe("toApiErrorFromResponse", () => {
  it("keeps the error that the server describes", () => {
    const body = {
      code: "validation_error",
      message: "Check the form.",
      fields: [{ field: "servings", message: "Too many." }],
    };
    expect(toApiErrorFromResponse(422, JSON.stringify(body))).toMatchObject({
      status: 422,
      ...body,
    });
  });

  it.each([
    ["a web page", "<html>Bad gateway</html>"],
    ["an empty body", ""],
    ["JSON without fields", '{"code":"x","message":"internal detail"}'],
    ["JSON with malformed fields", '{"code":"x","message":"internal detail","fields":[1]}'],
  ])("shows a general message for %s", (_name, body) => {
    expect(toApiErrorFromResponse(502, body)).toMatchObject({
      status: 502,
      code: "service_unavailable",
      message: SERVICE_UNAVAILABLE_MESSAGE,
      fields: [],
    });
  });

  it.each([
    [429, "too_many_requests"],
    [503, "service_unavailable"],
    [504, "service_unavailable"],
    [500, "internal_error"],
    [418, "unexpected_error"],
  ])("gives status %i the code %s", (status, code) => {
    expect(toApiErrorFromResponse(status, "").code).toBe(code);
  });
});

describe("extractFormErrors", () => {
  const fields = ["ingredients", "servings"] as const;

  it("puts each message next to its field, and the first message wins", () => {
    const error = apiError(422, "validation_error", [
      { field: "ingredients.0", message: "Too long." },
      { field: "ingredients.1", message: "Also too long." },
      { field: "servings", message: "Too many." },
    ]);
    expect(extractFormErrors(error, fields)).toEqual({
      fieldErrors: { ingredients: "Too long.", servings: "Too many." },
      formError: null,
    });
  });

  it("also shows a form message when a field isn't on the form", () => {
    const error = apiError(422, "validation_error", [
      { field: "servings", message: "Too many." },
      { field: "count", message: "Unknown." },
    ]);
    expect(extractFormErrors(error, fields)).toEqual({
      fieldErrors: { servings: "Too many." },
      formError: "Message for validation_error.",
    });
  });

  it("shows a form message when no field is named", () => {
    expect(extractFormErrors(apiError(409, "conflict"), fields).formError).toBe(
      "Message for conflict.",
    );
    expect(extractFormErrors(new Error("secret detail"), fields)).toEqual({
      fieldErrors: {},
      formError: "Something went wrong. Please try again.",
    });
  });
});

describe("formatDailyLimitMessage", () => {
  // The limit resets at midnight UTC. The tests run in Cairo time, two hours ahead in December.
  const resetTime = new Intl.DateTimeFormat(undefined, {
    hour: "numeric",
    minute: "2-digit",
  }).format(new Date("2026-12-02T00:00:00Z"));

  it("says tomorrow when the reset is on the next local day", () => {
    expect(formatDailyLimitMessage(new Date("2026-12-01T12:00:00Z"))).toBe(
      `You've reached your daily limit. You can try again tomorrow at ${resetTime}.`,
    );
  });

  it("says today when it is already past midnight for the user", () => {
    expect(formatDailyLimitMessage(new Date("2026-12-01T23:00:00Z"))).toBe(
      `You've reached your daily limit. You can try again today at ${resetTime}.`,
    );
  });
});

describe("messages for failed generation", () => {
  it("explains the daily limit and AI failures", () => {
    expect(getGenerationErrorMessage(apiError(429, "daily_limit_reached"))).toContain(
      "daily limit",
    );
    expect(getGenerationErrorMessage(apiError(504, "ai_timeout"))).toContain("took too long");
    expect(getGenerationErrorMessage(apiError(400, "other"))).toBe("Message for other.");
    expect(getGenerationErrorMessage(new Error("secret detail"))).not.toContain("secret");
  });

  it("reads the plain error object of a failed meal plan job", () => {
    expect(getMealPlanErrorMessage({ code: "ai_timeout", message: "x" })).toContain(
      "took too long",
    );
    expect(getMealPlanErrorMessage({ code: "other", message: "Job message." })).toBe(
      "Job message.",
    );
    expect(getMealPlanErrorMessage(null)).toBe("Could not generate a meal plan. Please try again.");
  });
});

describe("error checks", () => {
  it("treats a 404 status or a not_found code as not found", () => {
    expect(isNotFoundError(apiError(404, "other"))).toBe(true);
    expect(isNotFoundError(apiError(200, "not_found"))).toBe(true);
    expect(isNotFoundError(apiError(500, "internal_error"))).toBe(false);
    expect(isNotFoundError(new Error("not_found"))).toBe(false);
  });

  it("never shows the text of an unknown error", () => {
    expect(getErrorMessage(new Error("secret detail"))).toBe(
      "Something went wrong. Please try again.",
    );
  });
});
