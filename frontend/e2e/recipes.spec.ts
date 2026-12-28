import { expect, type Page, test } from "@playwright/test";

function makeRecipePayload(title: string) {
  return {
    title,
    instructions: "Step one.\nStep two.",
    ingredients: [{ name: "tomato", quantity: "1" }],
    dietary_tags: ["vegan"],
    servings: 2,
    total_minutes: 10,
  };
}

async function signInAsDemo(page: Page) {
  await page.goto("/");
  await expect(page).toHaveURL("/login");
  await page.getByRole("button", { name: "Try the demo account" }).click();
  await expect(page).toHaveURL("/");
  await expect(page.getByRole("heading", { name: "Generate recipes", level: 1 })).toBeVisible();
}

async function createRecipe(page: Page, title: string): Promise<string> {
  const response = await page.request.post("/bff/recipes", {
    data: makeRecipePayload(title),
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

function recipeLinkById(page: Page, recipeId: string) {
  return page
    .getByRole("main")
    .getByRole("link")
    .and(page.locator(`a[href="/recipes/${recipeId}"]`));
}

test("AC-REC-13: generate, save, view, and delete a recipe in sample mode", async ({ page }) => {
  const savedRecipesNavLink = page
    .getByRole("navigation", { name: "Main" })
    .getByRole("link", { name: "Saved recipes" });
  const savedRecipesHeading = page.getByRole("heading", { name: "Saved recipes", level: 1 });

  await signInAsDemo(page);
  await expect(page.getByText(/sample mode/i)).toBeVisible();

  await page.getByLabel("Ingredients").fill("tomato");
  await page.getByRole("button", { name: "Add" }).click();
  await expect(page.getByRole("button", { name: "Remove tomato" })).toBeVisible();
  await page.getByRole("button", { name: "Generate recipes" }).click();

  await expect(page.getByRole("heading", { name: "Generated recipes", level: 2 })).toBeVisible();
  await expect(page.getByText(/AI-generated/i)).toBeVisible();

  const firstRecipeCard = page.getByRole("article").first();
  const recipeTitle = (await firstRecipeCard.getByRole("heading", { level: 3 }).innerText()).trim();
  const saveButton = firstRecipeCard.getByRole("button", {
    name: `Save ${recipeTitle}`,
    exact: true,
  });
  await expect(saveButton).toBeVisible();
  await saveButton.click();

  const viewSavedLink = firstRecipeCard.getByRole("link", { name: "View saved recipe" });
  await expect(viewSavedLink).toBeVisible();
  const savedPath = await viewSavedLink.getAttribute("href");
  expect(savedPath).toMatch(/^\/recipes\/[0-9a-f-]{36}$/i);
  if (!savedPath) {
    throw new Error("Expected saved recipe link to include a recipe path.");
  }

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

  await page.getByRole("button", { name: "Delete" }).click();
  const confirmDialog = page.getByRole("dialog", { name: "Delete recipe?" });
  await expect(confirmDialog).toBeVisible();
  await expect(confirmDialog).toContainText(recipeTitle);
  await confirmDialog.getByRole("button", { name: "Delete recipe" }).click();

  await expect(page).toHaveURL(/\/recipes(\?|$)/);
  await expect(savedRecipesHeading).toBeVisible();
  await expect(savedRecipeLink).toHaveCount(0);

  await page.reload();
  await expect(savedRecipesHeading).toBeVisible();
  await expect(savedRecipeLink).toHaveCount(0);
});

test("REC-20: pagination keeps focus, shows busy state, and guards rapid presses", async ({
  page,
}) => {
  const createdIds: string[] = [];
  const heading = page.getByRole("heading", { name: "Saved recipes", level: 1 });
  const nextButton = page.getByRole("button", { name: "Next" });
  const previousButton = page.getByRole("button", { name: "Previous" });

  await signInAsDemo(page);
  try {
    const runTag = Date.now();
    for (let i = 0; i < 21; i += 1) {
      createdIds.push(await createRecipe(page, `Pagination Test ${runTag}-${i + 1}`));
    }

    await page.goto("/recipes");
    await expect(heading).toBeVisible();

    const pageInfoText = await page.getByText(/^Page 1 of \d+$/).innerText();
    const match = /^Page 1 of (\d+)$/.exec(pageInfoText);
    const totalPages = match ? Number.parseInt(match[1] ?? "0", 10) : 0;
    expect(totalPages).toBeGreaterThanOrEqual(2);

    let markStarted!: () => void;
    let releasePageTwo!: () => void;
    const pageTwoStarted = new Promise<void>((resolve) => {
      markStarted = resolve;
    });
    const pageTwoRelease = new Promise<void>((resolve) => {
      releasePageTwo = resolve;
    });

    const pageTwoPattern = "**/bff/recipes*";
    await page.route(pageTwoPattern, async (route) => {
      const url = new URL(route.request().url());
      if (url.searchParams.get("page") === "2") {
        markStarted();
        await pageTwoRelease;
      }
      await route.continue();
    });

    await nextButton.focus();
    await page.keyboard.press("Enter");
    await pageTwoStarted;
    await page.keyboard.press("Enter");

    await expect(page.getByText(`Page 1 of ${totalPages}`, { exact: true })).toBeVisible();
    await expect(page.locator('[aria-busy="true"]')).toBeVisible();
    await expect(nextButton).toBeFocused();

    releasePageTwo();
    await expect(page).toHaveURL(/\/recipes\?page=2$/);
    await expect(page.getByText(`Page 2 of ${totalPages}`, { exact: true })).toBeVisible();
    await expect(heading).toBeFocused();
    await page.unroute(pageTwoPattern);

    if (totalPages > 2) {
      await page.goto(`/recipes?page=${totalPages - 1}`);
      await expect(
        page.getByText(`Page ${totalPages - 1} of ${totalPages}`, { exact: true }),
      ).toBeVisible();
      await nextButton.focus();
      await page.keyboard.press("Enter");
      await page.keyboard.press("Enter");
    }

    await expect(page).toHaveURL(new RegExp(`/recipes\\?page=${totalPages}$`));
    await expect(
      page.getByText(`Page ${totalPages} of ${totalPages}`, { exact: true }),
    ).toBeVisible();
    await expect(nextButton).toBeDisabled();
    await expect(heading).toBeFocused();

    await previousButton.focus();
    await page.keyboard.press("Enter");
    await expect(
      page.getByText(`Page ${totalPages - 1} of ${totalPages}`, { exact: true }),
    ).toBeVisible();
    await expect(heading).toBeFocused();
  } finally {
    await deleteRecipes(page, createdIds);
  }
});

test("REC-21: delayed delete after leaving the recipe page clears cache without redirect", async ({
  page,
}) => {
  const createdIds: string[] = [];
  await signInAsDemo(page);

  try {
    const title = `Delayed Delete ${Date.now()}`;
    const recipeId = await createRecipe(page, title);
    createdIds.push(recipeId);

    const savedRecipesNav = page
      .getByRole("navigation", { name: "Main" })
      .getByRole("link", { name: "Saved recipes" });
    const generateNav = page
      .getByRole("navigation", { name: "Main" })
      .getByRole("link", { name: "Generate" });

    await page.goto("/recipes");
    const targetLink = recipeLinkById(page, recipeId);
    await expect(targetLink).toBeVisible();
    await targetLink.click();

    await expect(page).toHaveURL(`/recipes/${recipeId}`);
    await expect(page.getByRole("heading", { name: title, level: 1 })).toBeVisible();

    let deleteAttempts = 0;
    let markDeleteStarted!: () => void;
    let releaseDelete!: () => void;
    const deleteStarted = new Promise<void>((resolve) => {
      markDeleteStarted = resolve;
    });
    const deleteRelease = new Promise<void>((resolve) => {
      releaseDelete = resolve;
    });

    await page.route(`**/bff/recipes/${recipeId}`, async (route) => {
      if (route.request().method() === "DELETE") {
        deleteAttempts += 1;
        if (deleteAttempts === 1) {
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
        markDeleteStarted();
        await deleteRelease;
      }
      await route.continue();
    });

    const deleteButton = page.getByRole("button", { name: "Delete" });
    const confirmDialog = page.getByRole("dialog", { name: "Delete recipe?" });

    // Failed DELETE focuses the dialog error message; Escape closes and returns focus.
    await deleteButton.click();
    await confirmDialog.getByRole("button", { name: "Delete recipe" }).click();
    const deleteErrorAlert = confirmDialog.getByRole("alert");
    await expect(deleteErrorAlert).toBeVisible();
    await expect(deleteErrorAlert).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(confirmDialog).toBeHidden();
    await expect(deleteButton).toBeFocused();

    // Delayed DELETE after leaving the page clears cache without pulling user back.
    await deleteButton.click();
    await confirmDialog.getByRole("button", { name: "Delete recipe" }).click();
    await deleteStarted;

    await page.goBack();
    await expect(page).toHaveURL(/\/recipes(\?|$)/);
    await generateNav.click();
    await expect(page).toHaveURL("/");
    await expect(page.getByRole("heading", { name: "Generate recipes", level: 1 })).toBeVisible();

    const deleteDone = page.waitForResponse(
      (res) =>
        res.request().method() === "DELETE" && res.url().endsWith(`/bff/recipes/${recipeId}`),
    );
    releaseDelete();
    const deleteResponse = await deleteDone;
    expect(deleteResponse.status()).toBe(204);

    await expect(page).toHaveURL("/");
    await expect(page.getByRole("heading", { name: "Generate recipes", level: 1 })).toBeVisible();

    await savedRecipesNav.click();
    await expect(page).toHaveURL(/\/recipes(\?|$)/);
    await expect(recipeLinkById(page, recipeId)).toHaveCount(0);
  } finally {
    await deleteRecipes(page, createdIds);
  }
});

test("REC-21: delayed delete refreshes the recipes list on screen without requesting the deleted recipe", async ({
  page,
}) => {
  const createdIds: string[] = [];
  await signInAsDemo(page);

  try {
    const title = `Delayed Delete Refresh ${Date.now()}`;
    const recipeId = await createRecipe(page, title);
    createdIds.push(recipeId);

    await page.goto("/recipes");
    const targetLink = recipeLinkById(page, recipeId);
    await expect(targetLink).toBeVisible();
    await targetLink.click();

    await expect(page).toHaveURL(`/recipes/${recipeId}`);
    await expect(page.getByRole("heading", { name: title, level: 1 })).toBeVisible();

    let deleteHasStarted = false;
    let detailGetsAfterDelete = 0;
    let markDeleteStarted!: () => void;
    let releaseDelete!: () => void;
    const deleteStarted = new Promise<void>((resolve) => {
      markDeleteStarted = resolve;
    });
    const deleteRelease = new Promise<void>((resolve) => {
      releaseDelete = resolve;
    });

    await page.route(`**/bff/recipes/${recipeId}`, async (route) => {
      const method = route.request().method();
      const pathname = new URL(route.request().url()).pathname;
      if (pathname === `/bff/recipes/${recipeId}` && method === "DELETE") {
        deleteHasStarted = true;
        markDeleteStarted();
        await deleteRelease;
      } else if (deleteHasStarted && pathname === `/bff/recipes/${recipeId}` && method === "GET") {
        detailGetsAfterDelete += 1;
      }
      await route.continue();
    });

    await page.getByRole("button", { name: "Delete" }).click();
    const confirmDialog = page.getByRole("dialog", { name: "Delete recipe?" });
    await expect(confirmDialog).toBeVisible();
    await confirmDialog.getByRole("button", { name: "Delete recipe" }).click();
    await deleteStarted;

    const initialListLoaded = page.waitForResponse((res) => {
      const url = new URL(res.url());
      return res.request().method() === "GET" && url.pathname === "/bff/recipes";
    });
    await page.goBack();
    const initialListResponse = await initialListLoaded;
    expect(initialListResponse.status()).toBe(200);
    await expect(page).toHaveURL(/\/recipes(\?|$)/);
    await expect(recipeLinkById(page, recipeId)).toBeVisible();

    const deleteDone = page.waitForResponse(
      (res) =>
        res.request().method() === "DELETE" &&
        new URL(res.url()).pathname === `/bff/recipes/${recipeId}`,
    );
    const listRefreshed = page.waitForResponse((res) => {
      const url = new URL(res.url());
      return res.request().method() === "GET" && url.pathname === "/bff/recipes";
    });
    releaseDelete();
    expect((await deleteDone).status()).toBe(204);
    expect((await listRefreshed).status()).toBe(200);

    await expect(page).toHaveURL(/\/recipes(\?|$)/);
    await expect(recipeLinkById(page, recipeId)).toHaveCount(0);
    expect(detailGetsAfterDelete).toBe(0);
  } finally {
    await deleteRecipes(page, createdIds);
  }
});

test("SAVE-02: Generate again keeps results visible and sends original criteria with fresh: true", async ({
  page,
}) => {
  await signInAsDemo(page);

  const ingredientInput = page.getByRole("textbox", { name: "Ingredients" });
  const addButton = page.getByRole("button", { name: "Add", exact: true });
  const resultsHeading = page.getByRole("heading", {
    name: "Generated recipes",
    level: 2,
    exact: true,
  });

  await ingredientInput.fill("tomato");
  await addButton.click();
  await expect(page.getByRole("button", { name: "Remove tomato", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Generate recipes", exact: true }).click();

  await expect(resultsHeading).toBeVisible();
  const firstRecipeTitle = (
    await page.getByRole("article").first().getByRole("heading", { level: 3 }).innerText()
  ).trim();
  const generateAgainButton = page.getByRole("button", { name: "Generate again", exact: true });
  await expect(generateAgainButton).toBeVisible();

  // Change form criteria after results arrive.
  await ingredientInput.fill("pasta");
  await addButton.click();
  await expect(page.getByRole("button", { name: "Remove pasta", exact: true })).toBeVisible();
  await page.getByRole("spinbutton", { name: "Servings", exact: true }).fill("4");

  let capturedBody: unknown = null;
  let markStarted!: () => void;
  let releaseRegenerate!: () => void;
  const regenerateStarted = new Promise<void>((resolve) => {
    markStarted = resolve;
  });
  const regenerateRelease = new Promise<void>((resolve) => {
    releaseRegenerate = resolve;
  });

  await page.route("**/bff/recipes/generate", async (route) => {
    capturedBody = route.request().postDataJSON();
    markStarted();
    await regenerateRelease;
    await route.continue();
  });

  await generateAgainButton.click();
  await regenerateStarted;

  // Results stay visible while loading and the button shows busy state without dropping focus.
  await expect(
    page.getByRole("heading", { name: firstRecipeTitle, level: 3, exact: true }),
  ).toBeVisible();
  const loadingButton = page.getByRole("button", { name: "Generating again...", exact: true });
  await expect(loadingButton).toHaveAttribute("aria-busy", "true");
  await expect(loadingButton).toHaveAttribute("aria-disabled", "true");
  await expect(
    page.getByText("Generating new recipes... This can take up to a minute.", { exact: true }),
  ).toBeVisible();

  const regenerateDone = page.waitForResponse(
    (res) =>
      res.request().method() === "POST" && new URL(res.url()).pathname === "/bff/recipes/generate",
  );
  releaseRegenerate();
  expect((await regenerateDone).status()).toBe(200);
  await page.unroute("**/bff/recipes/generate");

  expect(capturedBody).toEqual({
    ingredients: ["tomato"],
    dietary_preferences: [],
    notes: null,
    servings: 2,
    count: 3,
    fresh: true,
  });
  await expect(generateAgainButton).toBeVisible();
  await expect(resultsHeading).toBeVisible();
});

test("MCP-11: shows inspiration links, attribution, and wraps long titles at 360px", async ({
  page,
}) => {
  await page.setViewportSize({ width: 360, height: 740 });
  const createdIds: string[] = [];
  const longTitle = `Superlongunbrokentitle${"x".repeat(120)}`;
  const htmlTitle = "<img src=x onerror=alert(1)>";
  const inspiredBy = [
    {
      source_id: "52772",
      title: "Test Chicken Casserole",
      url: "https://www.themealdb.com/meal/52772",
    },
    {
      source_id: "52773",
      title: longTitle,
      url: "https://www.themealdb.com/meal/52773",
    },
    {
      source_id: "52774",
      title: htmlTitle,
      url: "https://www.themealdb.com/meal/52774",
    },
  ];
  const recipeTitle = `Inspired Pasta ${Date.now()}`;

  await signInAsDemo(page);
  try {
    // Sample mode without inspiration does not show "Inspired by" or TheMealDB attribution.
    await page.getByLabel("Ingredients").fill("tomato");
    await page.getByRole("button", { name: "Add", exact: true }).click();
    await page.getByRole("button", { name: "Generate recipes", exact: true }).click();
    await expect(page.getByRole("heading", { name: "Generated recipes", level: 2 })).toBeVisible();
    await expect(page.getByText("Inspired by", { exact: true })).toHaveCount(0);
    await expect(page.getByText("Recipe data: TheMealDB")).toHaveCount(0);

    // Intercept generate to return inspiration links including long and HTML-like titles.
    await page.route("**/bff/recipes/generate", async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          recipes: [makeRecipePayload(recipeTitle)],
          inspired_by: inspiredBy,
        }),
      });
    });

    const mockedGenerate = page.waitForResponse(
      (res) =>
        res.request().method() === "POST" &&
        new URL(res.url()).pathname === "/bff/recipes/generate",
    );
    await page.getByRole("button", { name: "Generate again", exact: true }).click();
    expect((await mockedGenerate).status()).toBe(200);
    await page.unroute("**/bff/recipes/generate");

    await expect(page.getByRole("heading", { name: "Inspired by", level: 3 })).toBeVisible();
    await expect(page.getByText(/AI-generated/i)).toBeVisible();
    await expect(page.locator("img")).toHaveCount(0);

    for (const item of inspiredBy) {
      const link = page.getByRole("link", { name: `${item.title} (opens in a new tab)` });
      await expect(link).toBeVisible();
      await expect(link).toHaveAttribute("href", item.url);
      await expect(link).toHaveAttribute("target", "_blank");
      await expect(link).toHaveAttribute("rel", "noopener noreferrer");
    }

    const attributionLink = page.getByRole("link", { name: "TheMealDB (opens in a new tab)" });
    await expect(attributionLink).toBeVisible();
    await expect(attributionLink).toHaveAttribute("href", "https://www.themealdb.com/");
    await expect(attributionLink).toHaveAttribute("target", "_blank");
    await expect(attributionLink).toHaveAttribute("rel", "noopener noreferrer");

    const resultsOverflow = await page.evaluate(
      "document.documentElement.scrollWidth > document.documentElement.clientWidth",
    );
    expect(resultsOverflow).toBe(false);

    // Save sends inspired_by to the real backend and renders it on the recipe detail page.
    await page.getByRole("button", { name: `Save ${recipeTitle}`, exact: true }).click();
    const viewSavedLink = page.getByRole("link", { name: "View saved recipe" });
    await expect(viewSavedLink).toBeVisible();
    const savedPath = await viewSavedLink.getAttribute("href");
    expect(savedPath).toMatch(/^\/recipes\/[0-9a-f-]{36}$/i);
    if (!savedPath) {
      throw new Error("Expected saved recipe path.");
    }
    createdIds.push(savedPath.replace("/recipes/", ""));

    await viewSavedLink.click();
    await expect(page).toHaveURL(savedPath);
    await expect(page.getByRole("heading", { name: recipeTitle, level: 1 })).toBeVisible();
    await expect(page.getByText(/AI-generated/i)).toBeVisible();
    await expect(page.getByRole("heading", { name: "Inspired by", level: 2 })).toBeVisible();
    await expect(page.locator("img")).toHaveCount(0);

    for (const item of inspiredBy) {
      const link = page.getByRole("link", { name: `${item.title} (opens in a new tab)` });
      await expect(link).toBeVisible();
      await expect(link).toHaveAttribute("href", item.url);
      await expect(link).toHaveAttribute("target", "_blank");
      await expect(link).toHaveAttribute("rel", "noopener noreferrer");
    }

    const detailAttribution = page.getByRole("link", { name: "TheMealDB (opens in a new tab)" });
    await expect(detailAttribution).toBeVisible();
    await expect(detailAttribution).toHaveAttribute("href", "https://www.themealdb.com/");
    await expect(detailAttribution).toHaveAttribute("target", "_blank");
    await expect(detailAttribution).toHaveAttribute("rel", "noopener noreferrer");

    const detailOverflow = await page.evaluate(
      "document.documentElement.scrollWidth > document.documentElement.clientWidth",
    );
    expect(detailOverflow).toBe(false);
  } finally {
    await deleteRecipes(page, createdIds);
  }
});

test("AC-NOTE-01, CAL-02, IMG-05: note is sent, calories and a similar dish are shown", async ({
  page,
}) => {
  const photo = {
    title: "Tomato Pie",
    url: "https://www.themealdb.com/meal/3",
    image_url: "https://www.themealdb.com/images/media/meals/test.jpg",
  };
  const withPhoto = {
    ...makeRecipePayload("Photo Pasta"),
    inspired_by: [],
    calories_per_serving: 1450,
    photo,
  };
  const withoutPhoto = {
    ...makeRecipePayload("Plain Pasta"),
    inspired_by: [],
    calories_per_serving: null,
    photo: null,
  };
  await page.route(photo.image_url, (route) =>
    route.fulfill({
      contentType: "image/svg+xml",
      body: '<svg xmlns="http://www.w3.org/2000/svg" width="40" height="30"/>',
    }),
  );
  let sentNotes: unknown;
  await page.route("**/bff/recipes/generate", async (route) => {
    sentNotes = (route.request().postDataJSON() as { notes?: unknown }).notes;
    await route.fulfill({ json: { recipes: [withPhoto, withoutPhoto], inspired_by: [] } });
  });

  await signInAsDemo(page);
  await page.getByLabel("What would you like? (optional)").fill("Something quick and lemony");
  await page.getByRole("button", { name: "Generate recipes" }).click();

  const photoCard = page.getByRole("article").filter({ hasText: "Photo Pasta" });
  await expect(photoCard.getByRole("img", { name: "Similar dish: Tomato Pie" })).toBeVisible();
  await expect(photoCard.getByText("Similar dish, not this exact recipe")).toBeVisible();
  await expect(photoCard.getByText(/About 1,450 kcal/)).toBeVisible();
  expect(sentNotes).toBe("Something quick and lemony");

  const plainCard = page.getByRole("article").filter({ hasText: "Plain Pasta" });
  await expect(plainCard.getByText("No photo of a similar dish")).toBeVisible();
  await expect(plainCard.getByText(/kcal/)).toHaveCount(0);
});

test("AC-KEEP-01: forms and results stay when switching pages and are cleared on sign-out", async ({
  page,
}) => {
  const nav = page.getByRole("navigation", { name: "Main" });
  const notes = page.getByLabel("What would you like? (optional)");
  const removeTomato = page.getByRole("button", { name: "Remove tomato" });
  const resultsHeading = page.getByRole("heading", { name: "Generated recipes", level: 2 });
  const firstCard = page.getByRole("article").first();
  const viewSaved = firstCard.getByRole("link", { name: "View saved recipe" });
  const savedIds: string[] = [];

  // Tests that run at the same time share the demo account. Without this, a meal plan
  // that another test is generating would replace the form when it is ready.
  await page.route("**/bff/meal-plans?*", (route) =>
    route.fulfill({
      json: { plans: { items: [], page: 1, page_size: 20, total: 0 }, active_job: null },
    }),
  );

  await signInAsDemo(page);
  try {
    await page.getByLabel("Ingredients").fill("tomato");
    await page.getByRole("button", { name: "Add", exact: true }).click();
    await page.getByLabel("Vegetarian").check();
    await notes.fill("Something quick");
    await page.getByLabel("Servings").fill("4");
    await page.getByRole("button", { name: "Generate recipes" }).click();
    await expect(resultsHeading).toBeVisible();
    const title = await firstCard.getByRole("heading", { level: 3 }).innerText();
    await firstCard.getByRole("button", { name: /^Save / }).click();
    await expect(viewSaved).toBeVisible();
    savedIds.push(((await viewSaved.getAttribute("href")) ?? "").replace("/recipes/", ""));

    await nav.getByRole("link", { name: "Meal plans" }).click();
    await expect(page.getByRole("heading", { name: "Meal plans", level: 1 })).toBeVisible();
    await expect(notes).toHaveValue("");
    await notes.fill("A light week");

    await nav.getByRole("link", { name: "Generate" }).click();
    await expect(removeTomato).toBeVisible();
    await expect(page.getByLabel("Vegetarian")).toBeChecked();
    await expect(notes).toHaveValue("Something quick");
    await expect(page.getByLabel("Servings")).toHaveValue("4");
    await expect(resultsHeading).toBeVisible();
    await expect(firstCard.getByRole("heading", { level: 3 })).toHaveText(title);
    await expect(viewSaved).toBeVisible();

    await nav.getByRole("link", { name: "Meal plans" }).click();
    await expect(notes).toHaveValue("A light week");
  } finally {
    await deleteRecipes(page, savedIds);
  }

  await page.getByRole("button", { name: "Sign out" }).click();
  await page.getByRole("button", { name: "Try the demo account" }).click();
  await expect(page.getByRole("heading", { name: "Generate recipes", level: 1 })).toBeVisible();
  await expect(notes).toHaveValue("");
  await expect(removeTomato).toHaveCount(0);
  await expect(resultsHeading).toHaveCount(0);
});
