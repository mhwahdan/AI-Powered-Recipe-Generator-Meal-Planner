import { defineConfig, devices } from "@playwright/test";

// Set PLAYWRIGHT_BASE_URL to test against a different address (defaults to http://localhost:8080).
// Playwright expects the app containers to already be running and does not start them itself.
const baseURL = process.env.PLAYWRIGHT_BASE_URL?.trim() || "http://localhost:8080";

export default defineConfig({
  testDir: ".",
  outputDir: "../test-results",
  fullyParallel: false,
  forbidOnly: Boolean(process.env.CI),
  retries: 0,
  reporter: "list",
  globalSetup: "./global-setup.ts",
  use: {
    baseURL,
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },
  projects: [
    {
      name: "chromium",
      use: { ...devices["Desktop Chrome"] },
    },
  ],
});
