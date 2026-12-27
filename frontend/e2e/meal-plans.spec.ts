import { expect, type Page, test } from "@playwright/test";

const UUID_PATTERN = "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}";
const PLAN_URL_RE = new RegExp(`/meal-plans/(${UUID_PATTERN})$`, "i");
const RECIPE_URL_RE = new RegExp(`/recipes/(${UUID_PATTERN})$`, "i");

interface JobResponse {
  id: string;
  status: "queued" | "running" | "succeeded" | "failed";
  meal_plan_id: string | null;
}

interface MealPlansPageResponse {
  active_job: JobResponse | null;
}

interface MealPlanWeekResponse {
  id: string;
  title: string;
  days: {
    day: number;
    breakfast: { entry_id: string; title: string; recipe_id: string | null };
    lunch: { entry_id: string; title: string; recipe_id: string | null };
    dinner: { entry_id: string; title: string; recipe_id: string | null };
  }[];
}

async function signInAsDemo(page: Page) {
  await page.goto("/");
  await expect(page).toHaveURL("/login");
  await page.getByRole("button", { name: "Try the demo account" }).click();
  await expect(page).toHaveURL("/");
  await expect(page.getByRole("heading", { name: "Generate recipes", level: 1 })).toBeVisible();
}

async function waitForNoActiveJob(page: Page) {
  await expect
    .poll(
      async () => {
        const res = await page.request.get("/bff/meal-plans?page=1&page_size=1");
        if (!res.ok()) {
          return "error";
        }
        const body = (await res.json()) as MealPlansPageResponse;
        return body.active_job === null ? "idle" : body.active_job.status;
      },
      { timeout: 60_000, intervals: [500, 1000, 2000] },
    )
    .toBe("idle");
}

async function waitForJobResult(page: Page, jobId: string): Promise<JobResponse> {
  let latest: JobResponse | null = null;
  await expect
    .poll(
      async () => {
        const res = await page.request.get(`/bff/jobs/${jobId}`);
        if (!res.ok()) {
          return "error";
        }
        latest = (await res.json()) as JobResponse;
        return latest.status;
      },
      { timeout: 60_000, intervals: [500, 1000, 2000] },
    )
    .toMatch(/^(succeeded|failed)$/);
  if (!latest) {
    throw new Error(`Job ${jobId} did not return a response.`);
  }
  return latest;
}

async function cleanupMealPlanArtifacts(
  page: Page,
  state: { jobIds: string[]; planIds: string[]; recipeIds: string[] },
) {
  for (const jobId of state.jobIds) {
    try {
      const res = await page.request.get(`/bff/jobs/${jobId}`);
      if (res.ok()) {
        let job = (await res.json()) as JobResponse;
        if (job.status === "queued" || job.status === "running") {
          job = await waitForJobResult(page, jobId);
        }
        if (job.meal_plan_id) {
          state.planIds.push(job.meal_plan_id);
        }
      }
    } catch {
      // Best-effort cleanup.
    }
  }

  for (const planId of new Set(state.planIds)) {
    await page.request.delete(`/bff/meal-plans/${planId}`).catch(() => undefined);
  }
  for (const recipeId of new Set(state.recipeIds)) {
    await page.request.delete(`/bff/recipes/${recipeId}`).catch(() => undefined);
  }
}

test("AC-PLAN-12: generate a plan, reload during progress, open plan, and get full recipe", async ({
  page,
}) => {
  const created = { jobIds: [] as string[], planIds: [] as string[], recipeIds: [] as string[] };
  await signInAsDemo(page);

  try {
    await waitForNoActiveJob(page);

    const mealPlansNav = page
      .getByRole("navigation", { name: "Main" })
      .getByRole("link", { name: "Meal plans" });
    await mealPlansNav.click();
    await expect(page).toHaveURL(/\/meal-plans(\?|$)/);
    await expect(page.getByRole("heading", { name: "Meal plans", level: 1 })).toBeVisible();

    await page.getByLabel("Ingredients").fill("tomato");
    await page.getByRole("button", { name: "Add" }).click();
    await page.getByRole("checkbox", { name: "Vegetarian" }).check();

    const startResponsePromise = page.waitForResponse(
      (res) => res.request().method() === "POST" && res.url().endsWith("/bff/meal-plans/generate"),
    );
    await page.getByRole("button", { name: "Generate meal plan" }).click();
    const startResponse = await startResponsePromise;
    expect(startResponse.status()).toBe(202);
    const startedJob = (await startResponse.json()) as JobResponse;
    created.jobIds.push(startedJob.id);

    const progressRegion = page.getByRole("status").filter({ hasText: /couple of minutes/i });
    await expect(progressRegion).toBeVisible();
    await expect(progressRegion).toContainText(/leaving or reloading the page is fine/i);

    await page.reload();
    await expect(page.getByRole("heading", { name: "Meal plans", level: 1 })).toBeVisible();
    await expect(progressRegion).toBeVisible();
    await progressRegion.focus();
    await expect(progressRegion).toBeFocused();

    await expect(page).toHaveURL(PLAN_URL_RE, { timeout: 60_000 });
    const planMatch = PLAN_URL_RE.exec(page.url());
    const planId = planMatch?.[1];
    expect(planId).toBeTruthy();
    if (planId) {
      created.planIds.push(planId);
    }

    for (let day = 1; day <= 7; day += 1) {
      await expect(page.getByRole("heading", { name: `Day ${day}`, level: 2 })).toBeVisible();
    }
    const planHeading = page.getByRole("heading", { level: 1 });
    await expect(planHeading).not.toHaveText("Meal plan");
    await expect(planHeading).toBeFocused();

    await page.reload();
    await expect(page.getByRole("heading", { name: "Day 1", level: 2 })).toBeVisible();
    await expect(planHeading).not.toBeFocused();
    await expect(page.getByRole("button", { name: /^Get full recipe for /i })).toHaveCount(21);

    const getFirstRecipeBtn = page.getByRole("button", {
      name: /^Get full recipe for Day 1 Breakfast,/i,
    });
    await getFirstRecipeBtn.click();

    await expect(page).toHaveURL(RECIPE_URL_RE, { timeout: 60_000 });
    const recipeMatch = RECIPE_URL_RE.exec(page.url());
    const recipeId = recipeMatch?.[1];
    expect(recipeId).toBeTruthy();
    if (recipeId) {
      created.recipeIds.push(recipeId);
    }
    await expect(page.getByRole("heading", { name: "Ingredients", level: 2 })).toBeVisible();

    await page.goBack();
    await expect(page).toHaveURL(`/meal-plans/${planId}`);
    await expect(
      page.getByRole("link", { name: /^View recipe for Day 1 Breakfast,/i }),
    ).toBeVisible();
    await expect(
      page.getByRole("button", { name: /^Remove from plan for Day 1 Breakfast,/i }),
    ).toBeVisible();
  } finally {
    await cleanupMealPlanArtifacts(page, created);
  }
});

test("PLAN-25: deleting a recipe used in a plan explains how to remove it and works after unlinking", async ({
  page,
}) => {
  const created = { jobIds: [] as string[], planIds: [] as string[], recipeIds: [] as string[] };
  await signInAsDemo(page);

  try {
    await waitForNoActiveJob(page);

    const genRes = await page.request.post("/bff/meal-plans/generate", {
      data: { dietary_preferences: ["vegan"], servings: 2 },
    });
    expect(genRes.status()).toBe(202);
    const job = (await genRes.json()) as JobResponse;
    created.jobIds.push(job.id);

    const finishedJob = await waitForJobResult(page, job.id);
    expect(finishedJob.status).toBe("succeeded");
    expect(finishedJob.meal_plan_id).toBeTruthy();
    const planId = finishedJob.meal_plan_id ?? "";
    created.planIds.push(planId);

    const weekRes = await page.request.get(`/bff/meal-plans/${planId}`);
    expect(weekRes.status()).toBe(200);
    const week = (await weekRes.json()) as MealPlanWeekResponse;
    const entry = week.days[0]?.breakfast;
    expect(entry).toBeTruthy();
    if (!entry) {
      throw new Error("Expected Day 1 breakfast entry.");
    }

    const recipeRes = await page.request.post(
      `/bff/meal-plans/${planId}/entries/${entry.entry_id}/recipe`,
    );
    expect(recipeRes.status()).toBe(200);
    const recipe = (await recipeRes.json()) as { id: string; title: string };
    created.recipeIds.push(recipe.id);

    await page.goto(`/recipes/${recipe.id}`);
    await expect(page.getByRole("heading", { name: recipe.title, level: 1 })).toBeVisible();

    await page.getByRole("button", { name: "Delete" }).click();
    const recipeDialog = page.getByRole("dialog", { name: "Delete recipe?" });
    await expect(recipeDialog).toBeVisible();
    await recipeDialog.getByRole("button", { name: "Delete recipe" }).click();

    const alert = recipeDialog.getByRole("alert");
    await expect(alert).toBeVisible();
    await expect(alert).toContainText(/meal plan uses this recipe/i);
    await expect(alert).toContainText(/Remove from plan/i);

    const openPlansLink = alert.getByRole("link", { name: "Open meal plans" });
    await expect(openPlansLink).toHaveAttribute("href", "/meal-plans");
    await openPlansLink.click();
    await expect(page).toHaveURL(/\/meal-plans(\?|$)/);

    const planLink = page
      .getByRole("main")
      .getByRole("link")
      .and(page.locator(`a[href="/meal-plans/${planId}"]`));
    await expect(planLink).toBeVisible();
    await planLink.click();
    await expect(page).toHaveURL(`/meal-plans/${planId}`);

    await page.getByRole("button", { name: /^Remove from plan for Day 1 Breakfast,/i }).click();
    await expect(
      page.getByRole("button", { name: /^Get full recipe for Day 1 Breakfast,/i }),
    ).toBeVisible();

    await page.goto(`/recipes/${recipe.id}`);
    await page.getByRole("button", { name: "Delete" }).click();
    await expect(recipeDialog).toBeVisible();
    await recipeDialog.getByRole("button", { name: "Delete recipe" }).click();
    await expect(page).toHaveURL(/\/recipes(\?|$)/);

    await page.goto(`/meal-plans/${planId}`);
    await page.getByRole("button", { name: "Delete plan" }).click();
    const planDialog = page.getByRole("dialog", { name: "Delete meal plan?" });
    await expect(planDialog).toBeVisible();
    await expect(planDialog).toContainText(/saved recipes.*stay/i);
    await planDialog.getByRole("button", { name: "Delete plan" }).click();
    await expect(page).toHaveURL(/\/meal-plans(\?|$)/);
  } finally {
    await cleanupMealPlanArtifacts(page, created);
  }
});

test("PLAN-23: delayed delete refreshes the meal plans list on screen without requesting the deleted plan", async ({
  page,
}) => {
  const created = { jobIds: [] as string[], planIds: [] as string[], recipeIds: [] as string[] };
  await signInAsDemo(page);

  try {
    await waitForNoActiveJob(page);

    const genRes = await page.request.post("/bff/meal-plans/generate", {
      data: { dietary_preferences: ["vegetarian"], servings: 2 },
    });
    expect(genRes.status()).toBe(202);
    const job = (await genRes.json()) as JobResponse;
    created.jobIds.push(job.id);

    const finishedJob = await waitForJobResult(page, job.id);
    expect(finishedJob.status).toBe("succeeded");
    expect(finishedJob.meal_plan_id).toBeTruthy();
    const planId = finishedJob.meal_plan_id ?? "";
    created.planIds.push(planId);

    const planLink = page
      .getByRole("main")
      .getByRole("link")
      .and(page.locator(`a[href="/meal-plans/${planId}"]`));

    await page.goto("/meal-plans");
    await expect(planLink).toBeVisible();
    await planLink.click();

    await expect(page).toHaveURL(`/meal-plans/${planId}`);
    await expect(page.getByRole("heading", { name: "Day 1", level: 2 })).toBeVisible();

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

    await page.route(`**/bff/meal-plans/${planId}`, async (route) => {
      const method = route.request().method();
      const pathname = new URL(route.request().url()).pathname;
      if (pathname === `/bff/meal-plans/${planId}` && method === "DELETE") {
        deleteHasStarted = true;
        markDeleteStarted();
        await deleteRelease;
      } else if (deleteHasStarted && pathname === `/bff/meal-plans/${planId}` && method === "GET") {
        detailGetsAfterDelete += 1;
      }
      await route.continue();
    });

    await page.getByRole("button", { name: "Delete plan" }).click();
    const confirmDialog = page.getByRole("dialog", { name: "Delete meal plan?" });
    await expect(confirmDialog).toBeVisible();
    await confirmDialog.getByRole("button", { name: "Delete plan" }).click();
    await deleteStarted;

    const initialListLoaded = page.waitForResponse((res) => {
      const url = new URL(res.url());
      return res.request().method() === "GET" && url.pathname === "/bff/meal-plans";
    });
    await page.goBack();
    const initialListResponse = await initialListLoaded;
    expect(initialListResponse.status()).toBe(200);
    await expect(page).toHaveURL(/\/meal-plans(\?|$)/);
    await expect(planLink).toBeVisible();

    const deleteDone = page.waitForResponse(
      (res) =>
        res.request().method() === "DELETE" &&
        new URL(res.url()).pathname === `/bff/meal-plans/${planId}`,
    );
    const listRefreshed = page.waitForResponse((res) => {
      const url = new URL(res.url());
      return res.request().method() === "GET" && url.pathname === "/bff/meal-plans";
    });
    releaseDelete();
    expect((await deleteDone).status()).toBe(204);
    expect((await listRefreshed).status()).toBe(200);

    await expect(page).toHaveURL(/\/meal-plans(\?|$)/);
    await expect(planLink).toHaveCount(0);
    expect(detailGetsAfterDelete).toBe(0);
  } finally {
    await cleanupMealPlanArtifacts(page, created);
  }
});
