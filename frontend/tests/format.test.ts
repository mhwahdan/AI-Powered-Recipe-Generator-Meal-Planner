import { describe, expect, it } from "vitest";

import {
  MAX_INGREDIENT_LENGTH,
  MAX_INGREDIENTS,
  MAX_PAGE,
  formatAverageRating,
  formatDietName,
  formatDuration,
  formatServings,
  formatShortDate,
  formatStarOptionLabel,
  isValidUuid,
  parseInstructionSteps,
  parsePageParam,
  parseServings,
  validateNewIngredient,
} from "../src/recipes/format";

describe("validateNewIngredient", () => {
  it("trims a new ingredient", () => {
    expect(validateNewIngredient("  red onion ", ["rice"])).toEqual({
      kind: "add",
      value: "red onion",
    });
  });

  it("ignores blank input", () => {
    expect(validateNewIngredient("   ", [])).toEqual({ kind: "empty" });
  });

  it("finds a duplicate whatever its letter case", () => {
    expect(validateNewIngredient("TOMATO", ["Tomato"])).toEqual({ kind: "duplicate" });
  });

  it("accepts the longest allowed name and refuses one character more", () => {
    const longest = "a".repeat(MAX_INGREDIENT_LENGTH);
    expect(validateNewIngredient(longest, []).kind).toBe("add");
    expect(validateNewIngredient(`${longest}a`, []).kind).toBe("error");
  });

  it("refuses an ingredient once the list is full", () => {
    const items = Array.from({ length: MAX_INGREDIENTS }, (_, index) => `item ${index}`);
    expect(validateNewIngredient("one more", items.slice(1)).kind).toBe("add");
    expect(validateNewIngredient("one more", items).kind).toBe("error");
    expect(validateNewIngredient("item 3", items).kind).toBe("duplicate");
  });
});

describe("parseServings", () => {
  it.each([
    ["1", 1],
    [" 4 ", 4],
    ["12", 12],
  ])("accepts %j", (raw, expected) => {
    expect(parseServings(raw)).toBe(expected);
  });

  it.each(["", "0", "13", "-1", "2.5", "1e1", "two", "04"])("refuses %j", (raw) => {
    expect(parseServings(raw)).toBeNull();
  });
});

describe("parsePageParam", () => {
  it.each([
    ["3", 3],
    [null, 1],
    ["0", 1],
    ["-2", 1],
    ["1.5", 1],
    ["abc", 1],
    ["99999999999999999999", 1],
    [String(MAX_PAGE + 1), MAX_PAGE],
  ])("reads %j as page %i", (raw, expected) => {
    expect(parsePageParam(raw)).toBe(expected);
  });
});

describe("parseInstructionSteps", () => {
  it("removes step numbers and blank lines", () => {
    const text = "1. Chop the onion.\r\n\r\n2) Fry it.\nStep 3: Add rice.\n4 - Serve.\n";
    expect(parseInstructionSteps(text)).toEqual([
      "Chop the onion.",
      "Fry it.",
      "Add rice.",
      "Serve.",
    ]);
  });

  it("keeps a number that belongs to the sentence", () => {
    expect(parseInstructionSteps("2 eggs go in first.\n1.5 cups of water next.")).toEqual([
      "2 eggs go in first.",
      "1.5 cups of water next.",
    ]);
  });
});

describe("display text", () => {
  it.each([
    [null, null],
    [0, "0 min"],
    [59, "59 min"],
    [60, "1 hr"],
    [135, "2 hr 15 min"],
  ])("formats a duration of %j minutes", (minutes, expected) => {
    expect(formatDuration(minutes)).toBe(expected);
  });

  it("uses the singular for one", () => {
    expect(formatServings(1)).toBe("1 serving");
    expect(formatServings(2)).toBe("2 servings");
    expect(formatStarOptionLabel(1)).toBe("1 star");
    expect(formatStarOptionLabel(5)).toBe("5 stars");
  });

  it("shows an average with one decimal, or says that there is none", () => {
    expect(formatAverageRating(4)).toBe("4.0 out of 5");
    expect(formatAverageRating(null)).toBe("No ratings yet");
  });

  it("labels known diets and leaves other names alone", () => {
    expect(formatDietName("gluten_free")).toBe("Gluten-free");
    expect(formatDietName("toString")).toBe("toString");
  });

  it("returns no text for an invalid date", () => {
    expect(formatShortDate("not a date")).toBe("");
    expect(formatShortDate("2026-12-28T10:00:00Z")).not.toBe("");
  });
});

describe("isValidUuid", () => {
  it("accepts only a whole UUID", () => {
    const id = "3f2b8c1e-0d4a-4a53-9f0e-7b1c2d3e4f5a";
    expect(isValidUuid(id)).toBe(true);
    expect(isValidUuid(id.toUpperCase())).toBe(true);
    expect(isValidUuid(`${id}0`)).toBe(false);
    expect(isValidUuid("stats")).toBe(false);
  });
});
