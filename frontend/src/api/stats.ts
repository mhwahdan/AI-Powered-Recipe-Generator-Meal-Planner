import { bffClient } from "./client";
import { toInvalidResponseError } from "./errors";
import type { components } from "./schema";

export type NameCount = components["schemas"]["NameCount"];
export type RatedRecipe = components["schemas"]["RatedRecipe"];
export type Stats = components["schemas"]["Stats"];

export const statsQueryKey = ["stats"] as const;

export async function getStats(signal?: AbortSignal): Promise<Stats> {
  const { data, response } = await bffClient.GET("/bff/stats", { signal });
  if (data === undefined) {
    throw toInvalidResponseError(response.status, true);
  }
  return data;
}
