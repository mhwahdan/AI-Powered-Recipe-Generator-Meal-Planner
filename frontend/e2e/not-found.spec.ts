import { expect, test } from "@playwright/test";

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
