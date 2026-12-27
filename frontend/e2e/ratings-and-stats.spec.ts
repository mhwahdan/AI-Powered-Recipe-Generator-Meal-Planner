import { randomUUID } from "node:crypto";

import { expect, type Page, test } from "@playwright/test";

// Register a fresh account per test instead of reusing the shared demo account,
// so existing demo ratings cannot skew the expected 4.0 average or leak into stats.
async function registerFreshAccount(page: Page) {
  const email = `stats-e2e-${randomUUID()}@example.com`;
  await page.goto("/register");
  await expect(page.getByRole("heading", { name: "Create an account", level: 1 })).toBeVisible();
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill("ValidPassword123!");
  await page.getByRole("button", { name: "Create account" }).click();
  await expect(page).toHaveURL("/");
  await expect(page.getByRole("heading", { name: "Generate recipes", level: 1 })).toBeVisible();
}

async function createRecipe(
  page: Page,
  {
    title,
    ingredientName,
    dietaryTags = ["vegan"],
  }: { title: string; ingredientName: string; dietaryTags?: string[] },
): Promise<string> {
  const response = await page.request.post("/bff/recipes", {
    data: {
      title,
      instructions: "Step one.\nStep two.",
      ingredients: [{ name: ingredientName, quantity: "1" }],
      dietary_tags: dietaryTags,
      servings: 2,
      total_minutes: 15,
    },
  });
  expect(response.status()).toBe(201);
  const body = (await response.json()) as { id: string };
  expect(body.id).toMatch(/^[0-9a-f-]{36}$/i);
  return body.id;
}

async function deleteRecipes(page: Page, ids: readonly string[]) {
  for (const id of ids) {
    await page.request.delete(`/bff/recipes/${id}`).catch(() => undefined);
  }
}

test("AC-STAT-03: rate a recipe with keyboard, verify list and stats average of 4.0, and remove rating", async ({
  page,
}) => {
  const createdIds: string[] = [];
  await registerFreshAccount(page);

  const mainNav = page.getByRole("navigation", { name: "Main" });
  const statsNavLink = mainNav.getByRole("link", { name: "Stats" });
  const savedRecipesNavLink = mainNav.getByRole("link", { name: "Saved recipes" });

  try {
    // Empty stats state links to the Generate page and shows "No ratings yet".
    await statsNavLink.click();
    await expect(page).toHaveURL("/stats");
    await expect(page.getByRole("heading", { name: "Stats", level: 1 })).toBeVisible();
    await expect(page.getByText("No ratings yet")).toBeVisible();
    await expect(page.getByRole("link", { name: "Generate recipes" })).toHaveAttribute("href", "/");

    const title = `Rated Pasta ${Date.now()}`;
    const recipeId = await createRecipe(page, { title, ingredientName: "tomato" });
    createdIds.push(recipeId);

    await page.goto(`/recipes/${recipeId}`);
    await expect(page.getByRole("heading", { name: title, level: 1 })).toBeVisible();

    const ratingGroup = page.getByRole("group", { name: "Your rating" });
    const oneStar = ratingGroup.getByRole("radio", { name: "1 star" });
    const fourStars = ratingGroup.getByRole("radio", { name: "4 stars" });

    // Choose 4 stars using the keyboard (Tab/focus then ArrowRight).
    await oneStar.focus();
    await page.keyboard.press("ArrowRight");
    await page.keyboard.press("ArrowRight");
    await page.keyboard.press("ArrowRight");
    await expect(fourStars).toBeChecked();

    await page.getByLabel("Comment (optional)").fill("Great weeknight meal");
    const saveRatingButton = page.getByRole("button", { name: "Save rating" });
    const saveRatingDone = page.waitForResponse(
      (res) =>
        res.request().method() === "PUT" && res.url().endsWith(`/bff/recipes/${recipeId}/rating`),
    );
    await saveRatingButton.focus();
    await page.keyboard.press("Enter");
    expect((await saveRatingDone).status()).toBe(200);

    await expect(page.getByRole("status")).toContainText("Rating saved: 4 out of 5 stars.");
    await expect(saveRatingButton).toBeFocused();
    await expect(page.getByRole("button", { name: "Remove rating" })).toBeVisible();

    // Saved list shows the rating as text without a reload.
    await savedRecipesNavLink.click();
    await expect(page).toHaveURL(/\/recipes(\?|$)/);
    const savedLink = page
      .getByRole("main")
      .getByRole("link")
      .and(page.locator(`a[href="/recipes/${recipeId}"]`));
    await expect(savedLink).toBeVisible();
    await expect(savedLink).toContainText("4 out of 5 stars");

    // Stats page shows average 4.0 and links to the highest-rated recipe.
    await statsNavLink.click();
    await expect(page).toHaveURL("/stats");
    await expect(page.getByRole("heading", { name: "Stats", level: 1 })).toBeVisible();
    await expect(page.getByText("4.0 out of 5")).toBeVisible();
    await expect(page.getByText("tomato")).toBeVisible();
    await expect(page.getByText("Vegan")).toBeVisible();

    const highestRatedLink = page
      .getByRole("main")
      .getByRole("link")
      .and(page.locator(`a[href="/recipes/${recipeId}"]`));
    await expect(highestRatedLink).toBeVisible();
    await expect(highestRatedLink).toContainText(title);
    await expect(highestRatedLink).toContainText("4 out of 5 stars");

    await highestRatedLink.click();
    await expect(page).toHaveURL(`/recipes/${recipeId}`);
    await expect(fourStars).toBeChecked();
    await expect(page.getByLabel("Comment (optional)")).toHaveValue("Great weeknight meal");

    // Remove rating and verify focus moves to the first star radio button.
    const removeRatingDone = page.waitForResponse(
      (res) =>
        res.request().method() === "DELETE" &&
        res.url().endsWith(`/bff/recipes/${recipeId}/rating`),
    );
    await page.getByRole("button", { name: "Remove rating" }).click();
    expect((await removeRatingDone).status()).toBe(204);

    await expect(page.getByRole("button", { name: "Remove rating" })).toBeHidden();
    await expect(page.getByRole("status")).toContainText("Rating removed.");
    await expect(oneStar).toBeFocused();

    // Stats reflect removal without a reload.
    await statsNavLink.click();
    await expect(page).toHaveURL("/stats");
    await expect(page.getByText("No ratings yet")).toBeVisible();
  } finally {
    await deleteRecipes(page, createdIds);
  }
});

test("RATE-05, STAT-02, STAT-03: 360px layout fits with 100-char ingredient and empty stars shows error", async ({
  page,
}) => {
  const createdIds: string[] = [];
  await page.setViewportSize({ width: 360, height: 800 });
  await registerFreshAccount(page);

  const longIngredient = "a".repeat(100);
  try {
    const recipeId = await createRecipe(page, {
      title: `Mobile Check ${Date.now()}`,
      ingredientName: longIngredient,
      dietaryTags: ["dairy_free"],
    });
    createdIds.push(recipeId);

    const statsLink = page.getByRole("navigation", { name: "Main" }).getByRole("link", {
      name: "Stats",
    });
    await expect(statsLink).toBeVisible();
    await statsLink.click();
    await expect(page).toHaveURL("/stats");
    await expect(page.getByRole("heading", { name: "Stats", level: 1 })).toBeVisible();
    await expect(page.getByText(longIngredient)).toBeVisible();

    const statsOverflow = await page.evaluate(
      "document.documentElement.scrollWidth > document.documentElement.clientWidth",
    );
    expect(statsOverflow).toBe(false);

    await page.goto(`/recipes/${recipeId}`);
    await expect(page.getByRole("button", { name: "Save rating" })).toBeVisible();

    await page.getByRole("button", { name: "Save rating" }).click();
    await expect(page.getByText("Choose a star rating from 1 to 5.")).toBeVisible();
    await expect(
      page.getByRole("group", { name: "Your rating" }).getByRole("radio", { name: "1 star" }),
    ).toBeFocused();

    const detailOverflow = await page.evaluate(
      "document.documentElement.scrollWidth > document.documentElement.clientWidth",
    );
    expect(detailOverflow).toBe(false);
  } finally {
    await deleteRecipes(page, createdIds);
  }
});

test("STAT-03: header links are clickable without horizontal overflow at 920px and 1280px with a long email", async ({
  page,
}) => {
  await registerFreshAccount(page);
  const mainNav = page.getByRole("navigation", { name: "Main" });

  for (const width of [920, 1280]) {
    await page.setViewportSize({ width, height: 800 });

    const targets: { link: string; url: RegExp; heading: string }[] = [
      { link: "Saved recipes", url: /\/recipes(\?|$)/, heading: "Saved recipes" },
      { link: "Meal plans", url: /\/meal-plans(\?|$)/, heading: "Meal plans" },
      { link: "Stats", url: /\/stats$/, heading: "Stats" },
      { link: "Generate", url: /\/$/, heading: "Generate recipes" },
    ];

    for (const target of targets) {
      await mainNav.getByRole("link", { name: target.link, exact: true }).click();
      await expect(page).toHaveURL(target.url);
      await expect(page.getByRole("heading", { name: target.heading, level: 1 })).toBeVisible();

      const hasOverflow = await page.evaluate(
        "document.documentElement.scrollWidth > document.documentElement.clientWidth",
      );
      expect(hasOverflow).toBe(false);
    }
  }
});
