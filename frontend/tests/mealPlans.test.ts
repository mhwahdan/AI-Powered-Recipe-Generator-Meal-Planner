import { describe, expect, it } from "vitest";

import {
  type MealPlanWeek,
  type PlanDay,
  type PlannedMeal,
  updateMealRecipeInWeek,
} from "../src/api/mealPlans";

function day(name: string): PlanDay {
  const meal = (slot: string) => ({ entry_id: `${name}-${slot}`, recipe_id: null }) as PlannedMeal;
  return {
    breakfast: meal("breakfast"),
    lunch: meal("lunch"),
    dinner: meal("dinner"),
  } as PlanDay;
}

describe("updateMealRecipeInWeek", () => {
  const week = { id: "plan-1", days: [day("mon"), day("tue")] } as MealPlanWeek;

  it("links the recipe to one meal and leaves the rest as it was", () => {
    const next = updateMealRecipeInWeek(week, "tue-lunch", "recipe-1");

    expect(next.days[1]?.lunch.recipe_id).toBe("recipe-1");
    expect(next.days[1]?.breakfast.recipe_id).toBeNull();
    expect(next.days[1]?.dinner.recipe_id).toBeNull();
    expect(next.days[0]).toBe(week.days[0]);
    expect(week.days[1]?.lunch.recipe_id).toBeNull();
  });

  it("removes a link", () => {
    const linked = updateMealRecipeInWeek(week, "mon-dinner", "recipe-1");
    expect(updateMealRecipeInWeek(linked, "mon-dinner", null)).toEqual(week);
  });

  it("changes nothing for an unknown meal", () => {
    expect(updateMealRecipeInWeek(week, "other", "recipe-1")).toEqual(week);
  });
});
