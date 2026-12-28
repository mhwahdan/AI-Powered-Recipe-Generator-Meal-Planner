// jsdom's DOMException is not an Error, unlike the one in browsers and Node.
// @vitest-environment node

import { describe, expect, it, vi } from "vitest";

import { createBffClient } from "../src/api/client";

function clientReturning(respond: () => Response | Promise<Response>) {
  const fetchMock = vi.fn(async () => respond());
  return { client: createBffClient({ baseUrl: "http://localhost", fetch: fetchMock }), fetchMock };
}

describe("createBffClient", () => {
  it("returns the data of a successful response", async () => {
    const { client } = clientReturning(() => Response.json({ user: null }));
    const { data } = await client.GET("/bff/bootstrap");
    expect(data).toEqual({ user: null });
  });

  it("accepts a 204 response without a body", async () => {
    const { client } = clientReturning(() => new Response(null, { status: 204 }));
    await expect(client.POST("/bff/auth/logout")).resolves.toBeDefined();
  });

  it("throws the server's error", async () => {
    const { client } = clientReturning(() =>
      Response.json(
        { code: "not_authenticated", message: "Sign in first.", fields: [] },
        { status: 401 },
      ),
    );
    await expect(client.GET("/bff/stats")).rejects.toMatchObject({
      name: "ApiError",
      status: 401,
      code: "not_authenticated",
      message: "Sign in first.",
    });
  });

  it.each(["", "<html></html>"])("refuses the unreadable success body %j", async (body) => {
    const { client } = clientReturning(() => new Response(body, { status: 200 }));
    await expect(client.GET("/bff/stats")).rejects.toMatchObject({ code: "invalid_response" });
  });

  it("reports a lost connection as a network error", async () => {
    const { client } = clientReturning(() => Promise.reject(new TypeError("Failed to fetch")));
    await expect(client.GET("/bff/stats")).rejects.toMatchObject({
      status: 0,
      code: "network_error",
    });
  });

  it("passes on a cancelled request unchanged", async () => {
    const abort = new DOMException("Cancelled", "AbortError");
    const { client } = clientReturning(() => Promise.reject(abort));
    await expect(client.GET("/bff/stats")).rejects.toBe(abort);
  });

  it("never sends a request outside /bff", async () => {
    const { client, fetchMock } = clientReturning(() => Response.json({}));
    await expect(client.GET("/api/health" as "/bff/health")).rejects.toMatchObject({
      code: "invalid_request",
    });
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
