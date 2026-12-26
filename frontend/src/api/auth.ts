import { bffClient } from "./client";
import { toInvalidResponseError } from "./errors";
import type { components } from "./schema";

export type BootstrapData = components["schemas"]["Bootstrap"];
export type User = components["schemas"]["User"];
export type LoginRequest = components["schemas"]["LoginRequest"];
export type RegisterRequest = components["schemas"]["RegisterRequest"];

export async function fetchBootstrap(): Promise<BootstrapData> {
  const { data, response } = await bffClient.GET("/bff/bootstrap");
  if (data === undefined) {
    throw toInvalidResponseError(response.status, true);
  }
  return data;
}

export async function login(body: LoginRequest): Promise<User> {
  const { data, response } = await bffClient.POST("/bff/auth/login", { body });
  if (data === undefined) {
    throw toInvalidResponseError(response.status, true);
  }
  return data;
}

export async function register(body: RegisterRequest): Promise<User> {
  const { data, response } = await bffClient.POST("/bff/auth/register", { body });
  if (data === undefined) {
    throw toInvalidResponseError(response.status, true);
  }
  return data;
}

export async function loginDemo(): Promise<User> {
  const { data, response } = await bffClient.POST("/bff/auth/demo");
  if (data === undefined) {
    throw toInvalidResponseError(response.status, true);
  }
  return data;
}

export async function logout(): Promise<void> {
  await bffClient.POST("/bff/auth/logout");
}
