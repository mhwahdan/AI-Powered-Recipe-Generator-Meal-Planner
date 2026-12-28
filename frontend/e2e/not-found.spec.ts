import { randomUUID } from "node:crypto";

import { expect, type Page, test } from "@playwright/test";

// Register a fresh account so parallel workers creating meal plans on the shared demo account
// cannot hide the Meal plans form while a job is active.
async function registerFreshAccount(page: Page) {
  const email = `not-found-e2e-${randomUUID()}@example.com`;
  await page.goto("/register");
  await expect(page.getByRole("heading", { name: "Create an account", level: 1 })).toBeVisible();
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill("ValidPassword123!");
  await page.getByRole("button", { name: "Create account" }).click();
  await expect(page).toHaveURL("/");
  await expect(page.getByRole("heading", { name: "Generate recipes", level: 1 })).toBeVisible();
}

test("FIN-01: unknown address shows Page not found signed out and signed in", async ({ page }) => {
  const notFoundHeading = page.getByRole("heading", { name: "Page not found", level: 1 });
  const goHomeLink = page.getByRole("link", { name: "Go back home" });
  const header = page.getByRole("banner");

  // Signed out: unknown address shows "Page not found" without the signed-in header.
  await page.goto("/does-not-exist");
  await expect(page).toHaveURL("/does-not-exist");
  await expect(page).toHaveTitle("Page not found - Meal Planner");
  await expect(page.getByRole("heading", { level: 1 })).toHaveCount(1);
  await expect(notFoundHeading).toBeVisible();
  await expect(header).toHaveCount(0);
  await expect(goHomeLink).toBeVisible();
  await expect(goHomeLink).toHaveAttribute("href", "/");

  // Clicking "Go back home" redirects signed-out visitors to /login.
  await goHomeLink.click();
  await expect(page).toHaveURL("/login");
  await page.getByRole("button", { name: "Try the demo account" }).click();
  await expect(page).toHaveURL("/");
  await expect(page.getByRole("heading", { name: "Generate recipes", level: 1 })).toBeVisible();

  // Signed in: unknown address shows "Page not found" and keeps the header.
  await page.goto("/does-not-exist");
  await expect(page).toHaveURL("/does-not-exist");
  await expect(page).toHaveTitle("Page not found - Meal Planner");
  await expect(page.getByRole("heading", { level: 1 })).toHaveCount(1);
  await expect(notFoundHeading).toBeVisible();
  await expect(header).toBeVisible();
  await expect(header).toContainText("demo@example.com");
  await expect(header.getByRole("button", { name: "Sign out" })).toBeVisible();
  await expect(goHomeLink).toBeVisible();

  await goHomeLink.click();
  await expect(page).toHaveURL("/");
  await expect(page.getByRole("heading", { name: "Generate recipes", level: 1 })).toBeVisible();
});

test("FIN-02: query error shows Try again and preserves focus through retry", async ({ page }) => {
  await page.goto("/");
  await expect(page).toHaveURL("/login");
  await page.getByRole("button", { name: "Try the demo account" }).click();
  await expect(page).toHaveURL("/");
  await expect(page.getByRole("heading", { name: "Generate recipes", level: 1 })).toBeVisible();

  let statsAttempts = 0;
  await page.route("**/bff/stats", async (route) => {
    if (route.request().method() === "GET") {
      statsAttempts += 1;
      if (statsAttempts === 1) {
        await route.fulfill({
          status: 503,
          contentType: "application/json",
          body: JSON.stringify({
            code: "service_unavailable",
            message: "The service is temporarily unavailable. Please try again.",
            fields: [],
          }),
        });
        return;
      }
    }
    await route.continue();
  });

  await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Stats" }).click();
  await expect(page).toHaveURL("/stats");

  const errorAlert = page.getByRole("alert");
  await expect(errorAlert).toBeVisible();
  await expect(errorAlert).toBeFocused();

  const tryAgainButton = page.getByRole("button", { name: "Try again" });
  await expect(tryAgainButton).toBeVisible();
  await tryAgainButton.focus();
  await page.keyboard.press("Enter");

  const statsHeading = page.getByRole("heading", { name: "Stats", level: 1 });
  await expect(statsHeading).toBeVisible();
  await expect(statsHeading).toBeFocused();
});

test("FIN-02: background refresh error on Meal plans does not steal focus from ingredient input", async ({
  page,
  context,
}) => {
  await registerFreshAccount(page);

  await page
    .getByRole("navigation", { name: "Main" })
    .getByRole("link", { name: "Meal plans" })
    .click();
  await expect(page).toHaveURL(/\/meal-plans(\?|$)/);
  await expect(page.getByRole("heading", { name: "Meal plans", level: 1 })).toBeVisible();

  const ingredientInput = page.getByLabel("Ingredients");
  await expect(ingredientInput).toBeVisible();
  await ingredientInput.click();
  await ingredientInput.type("tom");
  await expect(ingredientInput).toBeFocused();

  await page.route("**/bff/meal-plans*", async (route) => {
    if (route.request().method() === "GET") {
      await route.fulfill({
        status: 503,
        contentType: "application/json",
        body: JSON.stringify({
          code: "service_unavailable",
          message: "The service is temporarily unavailable. Please try again.",
          fields: [],
        }),
      });
      return;
    }
    await route.continue();
  });

  const failedRefresh = page.waitForResponse(
    (res) =>
      res.request().method() === "GET" &&
      new URL(res.url()).pathname === "/bff/meal-plans" &&
      res.status() === 503,
  );
  await context.setOffline(true);
  await context.setOffline(false);
  await failedRefresh;

  await expect(page.getByRole("alert")).toBeVisible();
  await expect(ingredientInput).toBeFocused();
  await page.keyboard.type("ato");
  await expect(ingredientInput).toHaveValue("tomato");
});
