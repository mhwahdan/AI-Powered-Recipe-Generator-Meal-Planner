import { afterEach, describe, expect, it, vi } from "vitest";

import type { User } from "../src/api/auth";
import {
  clearSessionAfterLogout,
  completeSignInCache,
  getBootstrapUser,
  isSignedOutRedirect,
} from "../src/api/bootstrap";
import { isSameSignedInUser } from "../src/api/cache";
import { handleNotAuthenticatedError, setNotAuthenticatedHandler } from "../src/api/queryClient";
import { TEST_USER, apiError, createSignedInClient } from "./helpers";

afterEach(() => {
  setNotAuthenticatedHandler(null);
});

describe("session cache", () => {
  it("removes the user's data on logout", () => {
    const client = createSignedInClient();
    client.setQueryData(["recipes", "list"], ["private"]);

    clearSessionAfterLogout(client);

    expect(getBootstrapUser(client)).toBeNull();
    expect(client.getQueryData(["recipes", "list"])).toBeUndefined();
    expect(isSignedOutRedirect()).toBe(true);
  });

  it("removes the previous user's data when another user signs in", () => {
    const client = createSignedInClient();
    client.setQueryData(["stats"], { total: 5 });
    const other = { ...TEST_USER, id: "user-2" } as User;

    completeSignInCache(client, other);

    expect(client.getQueryData(["stats"])).toBeUndefined();
    expect(isSameSignedInUser(client, "user-2")).toBe(true);
    expect(isSameSignedInUser(client, TEST_USER.id)).toBe(false);
    expect(isSignedOutRedirect()).toBe(false);
  });

  it("never matches a missing user", () => {
    expect(isSameSignedInUser(createSignedInClient(null), null)).toBe(false);
  });
});

describe("handleNotAuthenticatedError", () => {
  it("ends the session once when it has expired", () => {
    const client = createSignedInClient();
    const handler = vi.fn();
    setNotAuthenticatedHandler(handler);
    client.setQueryData(["stats"], { total: 5 });
    const error = apiError(401, "not_authenticated");

    expect(handleNotAuthenticatedError(client, error)).toBe(true);
    expect(handleNotAuthenticatedError(client, error)).toBe(false);

    expect(handler).toHaveBeenCalledTimes(1);
    expect(getBootstrapUser(client)).toBeNull();
    expect(client.getQueryData(["stats"])).toBeUndefined();
  });

  it("keeps the session for other errors, such as a wrong password", () => {
    const client = createSignedInClient();
    expect(handleNotAuthenticatedError(client, apiError(401, "invalid_credentials"))).toBe(false);
    expect(handleNotAuthenticatedError(client, new Error("not_authenticated"))).toBe(false);
    expect(getBootstrapUser(client)).toEqual(TEST_USER);
  });

  it("runs when any query fails", async () => {
    const client = createSignedInClient();
    const handler = vi.fn();
    setNotAuthenticatedHandler(handler);
    const failing = client.fetchQuery({
      queryKey: ["stats"],
      queryFn: () => Promise.reject(apiError(401, "not_authenticated")),
    });

    await expect(failing).rejects.toMatchObject({ code: "not_authenticated" });
    expect(handler).toHaveBeenCalledTimes(1);
  });
});
