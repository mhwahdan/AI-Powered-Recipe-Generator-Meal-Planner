import { expect, test } from "@playwright/test";

test("AC-REC-13: generate, save, view, and delete a recipe in sample mode", async ({ page }) => {
  const demoButton = page.getByRole("button", { name: "Try the demo account" });
  const generateHeading = page.getByRole("heading", { name: "Generate recipes", level: 1 });
  const ingredientInput = page.getByLabel("Ingredients");
  const addButton = page.getByRole("button", { name: "Add" });
  const generateButton = page.getByRole("button", { name: "Generate recipes" });
  const resultsHeading = page.getByRole("heading", { name: "Generated recipes", level: 2 });
  const savedRecipesNavLink = page
    .getByRole("navigation", { name: "Main" })
    .getByRole("link", { name: "Saved recipes" });
  const savedRecipesHeading = page.getByRole("heading", { name: "Saved recipes", level: 1 });

  // Sign in with the demo account.
  await page.goto("/");
  await expect(page).toHaveURL("/login");
  await demoButton.click();
  await expect(page).toHaveURL("/");
  await expect(generateHeading).toBeVisible();
  await expect(page.getByText(/sample mode/i)).toBeVisible();

  // Add an ingredient and generate recipes.
  await ingredientInput.fill("tomato");
  await addButton.click();
  await expect(page.getByRole("button", { name: "Remove tomato" })).toBeVisible();
  await generateButton.click();

  await expect(resultsHeading).toBeVisible();
  await expect(page.getByText(/AI-generated/i)).toBeVisible();

  // Save the first generated recipe and record its unique recipe URL.
  const firstRecipeCard = page.getByRole("article").first();
  const recipeTitle = (await firstRecipeCard.getByRole("heading", { level: 3 }).innerText()).trim();
  await firstRecipeCard.getByRole("button", { name: "Save" }).click();

  const viewSavedLink = firstRecipeCard.getByRole("link", { name: "View saved recipe" });
  await expect(viewSavedLink).toBeVisible();
  const savedPath = await viewSavedLink.getAttribute("href");
  expect(savedPath).toMatch(/^\/recipes\/[0-9a-f-]{36}$/i);
  if (!savedPath) {
    throw new Error("Expected saved recipe link to include a recipe path.");
  }

  // Open the saved recipe from Saved recipes by its unique address (safe on shared demo data).
  await savedRecipesNavLink.click();
  await expect(page).toHaveURL(/\/recipes(\?|$)/);
  await expect(savedRecipesHeading).toBeVisible();

  const savedRecipeLink = page
    .getByRole("main")
    .getByRole("link")
    .and(page.locator(`a[href="${savedPath}"]`));
  await expect(savedRecipeLink).toBeVisible();
  await savedRecipeLink.click();

  await expect(page).toHaveURL(savedPath);
  await expect(page.getByRole("heading", { name: recipeTitle, level: 1 })).toBeVisible();

  // Delete the recipe through the confirmation dialog.
  await page.getByRole("button", { name: "Delete" }).click();
  const confirmDialog = page.getByRole("dialog", { name: "Delete recipe?" });
  await expect(confirmDialog).toBeVisible();
  await expect(confirmDialog).toContainText(recipeTitle);
  await confirmDialog.getByRole("button", { name: "Delete recipe" }).click();

  // Confirm it is gone immediately and after reload.
  await expect(page).toHaveURL(/\/recipes(\?|$)/);
  await expect(savedRecipesHeading).toBeVisible();
  await expect(savedRecipeLink).toHaveCount(0);

  await page.reload();
  await expect(savedRecipesHeading).toBeVisible();
  await expect(savedRecipeLink).toHaveCount(0);
});
