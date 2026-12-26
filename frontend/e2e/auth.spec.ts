import { expect, test } from "@playwright/test";

const DEMO_EMAIL = "demo@example.com";

test("AC-UI-01: demo account sign-in persists across reload and sign-out works", async ({
  page,
}) => {
  const emailField = page.getByLabel("Email");
  const passwordField = page.getByLabel("Password");
  const signInHeading = page.getByRole("heading", { name: "Sign in", level: 1 });
  const welcomeHeading = page.getByRole("heading", { name: "Welcome to Meal Planner", level: 1 });
  const demoButton = page.getByRole("button", { name: "Try the demo account" });
  const signOutButton = page.getByRole("button", { name: "Sign out" });
  const header = page.getByRole("banner");

  // Signed out: opening / shows the login page.
  await page.goto("/");
  await expect(page).toHaveURL("/login");
  await expect(signInHeading).toBeVisible();
  await expect(emailField).toBeVisible();
  await expect(passwordField).toBeVisible();
  await expect(demoButton).toBeVisible();

  // One click on "Try the demo account" signs in and shows the demo email.
  await demoButton.click();
  await expect(page).toHaveURL("/");
  await expect(welcomeHeading).toBeVisible();
  await expect(header).toBeVisible();
  await expect(header).toContainText(DEMO_EMAIL);
  await expect(signOutButton).toBeVisible();

  // Still signed in after a reload.
  await page.reload();
  await expect(page).toHaveURL("/");
  await expect(welcomeHeading).toBeVisible();
  await expect(header).toBeVisible();
  await expect(header).toContainText(DEMO_EMAIL);
  await expect(signOutButton).toBeVisible();

  // Sign out returns to the login page.
  await signOutButton.click();
  await expect(page).toHaveURL("/login");
  await expect(signInHeading).toBeVisible();
  await expect(demoButton).toBeVisible();
  await expect(signOutButton).toBeHidden();

  // Sign in with the demo account a second time without reloading the page.
  await demoButton.click();
  await expect(page).toHaveURL("/");
  await expect(welcomeHeading).toBeVisible();
  await expect(header).toBeVisible();
  await expect(header).toContainText(DEMO_EMAIL);
  await expect(signOutButton).toBeVisible();

  // Sign out, open / again, and confirm the login page is shown.
  await signOutButton.click();
  await expect(page).toHaveURL("/login");
  await expect(signInHeading).toBeVisible();
  await expect(signOutButton).toBeHidden();

  await page.goto("/");
  await expect(page).toHaveURL("/login");
  await expect(signInHeading).toBeVisible();
  await expect(emailField).toBeVisible();
  await expect(passwordField).toBeVisible();
  await expect(demoButton).toBeVisible();
});
