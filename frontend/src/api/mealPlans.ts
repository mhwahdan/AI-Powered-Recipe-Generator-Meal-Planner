import { bffClient } from "./client";
import { toInvalidResponseError } from "./errors";
import type { Recipe } from "./recipes";
import type { components } from "./schema";

export type GenerateMealPlanRequest = components["schemas"]["GenerateMealPlanRequest"];
export type Job = components["schemas"]["Job"];
export type MealPlanSummary = components["schemas"]["MealPlanSummary"];
export type MealPlanPage = components["schemas"]["MealPlanPage"];
export type MealPlansView = components["schemas"]["MealPlansView"];
export type PlannedMeal = components["schemas"]["PlannedMeal"];
export type PlanDay = components["schemas"]["PlanDay"];
export type MealPlanWeek = components["schemas"]["MealPlanWeek"];

export type MealSlot = "breakfast" | "lunch" | "dinner";

export const mealPlansKeyPrefix = ["meal-plans"] as const;
export const mealPlansListKeyPrefix = ["meal-plans", "list"] as const;

export function mealPlansPageQueryKey(page: number, pageSize: number) {
  return ["meal-plans", "list", { page, pageSize }] as const;
}

export function mealPlanDetailQueryKey(planId: string) {
  return ["meal-plans", "detail", planId] as const;
}

export async function generateMealPlan(body: GenerateMealPlanRequest): Promise<Job> {
  const { data, response } = await bffClient.POST("/bff/meal-plans/generate", { body });
  if (data === undefined) {
    throw toInvalidResponseError(response.status, true);
  }
  return data;
}

export async function getJob(jobId: string, signal?: AbortSignal): Promise<Job> {
  const { data, response } = await bffClient.GET("/bff/jobs/{job_id}", {
    params: { path: { job_id: jobId } },
    signal,
  });
  if (data === undefined) {
    throw toInvalidResponseError(response.status, true);
  }
  return data;
}

export async function getMealPlansPage(
  page: number,
  pageSize: number,
  signal?: AbortSignal,
): Promise<MealPlansView> {
  const { data, response } = await bffClient.GET("/bff/meal-plans", {
    params: { query: { page, page_size: pageSize } },
    signal,
  });
  if (data === undefined) {
    throw toInvalidResponseError(response.status, true);
  }
  return data;
}

export async function getMealPlanWeek(planId: string, signal?: AbortSignal): Promise<MealPlanWeek> {
  const { data, response } = await bffClient.GET("/bff/meal-plans/{plan_id}", {
    params: { path: { plan_id: planId } },
    signal,
  });
  if (data === undefined) {
    throw toInvalidResponseError(response.status, true);
  }
  return data;
}

export async function deleteMealPlan(planId: string): Promise<void> {
  await bffClient.DELETE("/bff/meal-plans/{plan_id}", {
    params: { path: { plan_id: planId } },
  });
}

export async function createEntryRecipe(planId: string, entryId: string): Promise<Recipe> {
  const { data, response } = await bffClient.POST(
    "/bff/meal-plans/{plan_id}/entries/{entry_id}/recipe",
    { params: { path: { plan_id: planId, entry_id: entryId } } },
  );
  if (data === undefined) {
    throw toInvalidResponseError(response.status, true);
  }
  return data;
}

export async function unlinkEntryRecipe(planId: string, entryId: string): Promise<void> {
  await bffClient.DELETE("/bff/meal-plans/{plan_id}/entries/{entry_id}/recipe", {
    params: { path: { plan_id: planId, entry_id: entryId } },
  });
}

export function updateMealRecipeInWeek(
  week: MealPlanWeek,
  entryId: string,
  recipeId: string | null,
): MealPlanWeek {
  return {
    ...week,
    days: week.days.map((day) => {
      const updateSlot = (meal: PlannedMeal): PlannedMeal =>
        meal.entry_id === entryId ? { ...meal, recipe_id: recipeId } : meal;
      if (
        day.breakfast.entry_id !== entryId &&
        day.lunch.entry_id !== entryId &&
        day.dinner.entry_id !== entryId
      ) {
        return day;
      }
      return {
        ...day,
        breakfast: updateSlot(day.breakfast),
        lunch: updateSlot(day.lunch),
        dinner: updateSlot(day.dinner),
      };
    }),
  };
}
