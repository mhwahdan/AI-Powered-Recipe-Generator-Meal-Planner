import type { FullConfig } from "@playwright/test";

const DEFAULT_BASE_URL = "http://localhost:8080";
const REACHABILITY_TIMEOUT_MS = 5_000;

function formatErrorReason(error: unknown): string {
  if (error instanceof Error) {
    return error.message;
  }
  return String(error);
}

export default async function globalSetup(config: FullConfig): Promise<void> {
  const baseURL = config.projects[0]?.use.baseURL ?? DEFAULT_BASE_URL;

  let healthUrl: URL;
  try {
    healthUrl = new URL("/bff/health", baseURL);
  } catch (error) {
    throw new Error(
      `Invalid PLAYWRIGHT_BASE_URL "${baseURL}": ${formatErrorReason(error)}. ` +
        `Expected an HTTP(S) URL such as ${DEFAULT_BASE_URL}.`,
      { cause: error },
    );
  }

  let response: Response;
  try {
    response = await fetch(healthUrl, {
      signal: AbortSignal.timeout(REACHABILITY_TIMEOUT_MS),
    });
  } catch (error) {
    throw new Error(
      `App is not reachable at ${baseURL} (health check ${healthUrl.href} failed: ${formatErrorReason(error)}). ` +
        `Start the containers from the repository root with: docker compose up --build --wait`,
      { cause: error },
    );
  }

  if (!response.ok) {
    throw new Error(
      `App is not ready at ${baseURL} (health check ${healthUrl.href} returned HTTP ${response.status}). ` +
        `Start or wait for the containers from the repository root with: docker compose up --build --wait`,
    );
  }
}
