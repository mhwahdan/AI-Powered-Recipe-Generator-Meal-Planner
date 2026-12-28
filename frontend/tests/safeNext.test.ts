import { describe, expect, it } from "vitest";

import { buildAuthPath, getNextFromSearch, sanitizeNext } from "../src/routing/safeNext";

describe("sanitizeNext", () => {
  it.each(["/", "/recipes", "/recipes?page=2#top", "/meal-plans/abc", "/login-help"])(
    "keeps the app path %j",
    (value) => {
      expect(sanitizeNext(value)).toBe(value);
    },
  );

  it.each([
    ["nothing", null],
    ["an empty value", ""],
    ["a relative path", "recipes"],
    ["another site", "https://evil.example/"],
    ["a protocol-relative URL", "//evil.example"],
    ["a script URL", "javascript:alert(1)"],
    ["a backslash", "/\\evil.example"],
    ["a tab", "/\t/evil.example"],
    ["encoded slashes", "/%2F%2Fevil.example"],
    ["an encoded backslash", "/%5Cevil.example"],
    ["an encoded newline", "/recipes%0A"],
    ["broken encoding", "/%E0%A4%A"],
    ["dots that leave two slashes", "/x/..//evil.example"],
  ])("replaces %s with the home page", (_name, value) => {
    expect(sanitizeNext(value)).toBe("/");
  });

  it.each(["/login", "/LOGIN", "/register?next=/x", "/%6Cogin", "/bff/auth/logout", "/api/health"])(
    "replaces the blocked path %j with the home page",
    (value) => {
      expect(sanitizeNext(value)).toBe("/");
    },
  );
});

describe("getNextFromSearch", () => {
  it("reads one next value", () => {
    expect(getNextFromSearch("?next=%2Frecipes%3Fpage%3D2")).toBe("/recipes?page=2");
  });

  it("ignores a missing or repeated value", () => {
    expect(getNextFromSearch("")).toBe("/");
    expect(getNextFromSearch("?next=/recipes&next=/stats")).toBe("/");
  });
});

describe("buildAuthPath", () => {
  it("adds next only when it is a page worth returning to", () => {
    expect(buildAuthPath("/login", "/recipes?page=2")).toBe("/login?next=%2Frecipes%3Fpage%3D2");
    expect(buildAuthPath("/login", "/")).toBe("/login");
    expect(buildAuthPath("/register", "//evil.example")).toBe("/register");
  });

  it("makes a path that getNextFromSearch reads back", () => {
    const next = "/recipes?page=2&sort=a b#top";
    const search = buildAuthPath("/login", next).slice("/login".length);
    expect(getNextFromSearch(search)).toBe(sanitizeNext(next));
  });
});
