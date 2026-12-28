import { bffClient } from "./client";
import { toInvalidResponseError } from "./errors";
import type { components } from "./schema";

export type Diet = components["schemas"]["Diet"];
export type GenerateRecipesRequest = components["schemas"]["GenerateRecipesRequest"];
export type GeneratedRecipes = components["schemas"]["GeneratedRecipes"];
export type Ingredient = components["schemas"]["Ingredient"];
export type Inspiration = components["schemas"]["Inspiration"];
export type Rating = components["schemas"]["Rating"];
export type RatingInput = components["schemas"]["RatingInput"];
export type Recipe = components["schemas"]["Recipe"];
export type RecipeContent = components["schemas"]["RecipeContent"];
export type RecipePhoto = components["schemas"]["RecipePhoto"];
export type RecipePage = components["schemas"]["RecipePage"];

export const recipesKeyPrefix = ["recipes"] as const;
export const recipesListKeyPrefix = ["recipes", "list"] as const;

export function recipesListQueryKey(page: number, pageSize: number) {
  return ["recipes", "list", { page, pageSize }] as const;
}

export function recipeDetailQueryKey(recipeId: string) {
  return ["recipes", "detail", recipeId] as const;
}

export async function generateRecipes(
  body: GenerateRecipesRequest,
  signal?: AbortSignal,
): Promise<GeneratedRecipes> {
  const { data, response } = await bffClient.POST("/bff/recipes/generate", { body, signal });
  if (data === undefined) {
    throw toInvalidResponseError(response.status, true);
  }
  return data;
}

export async function listRecipes(
  page: number,
  pageSize: number,
  signal?: AbortSignal,
): Promise<RecipePage> {
  const { data, response } = await bffClient.GET("/bff/recipes", {
    params: { query: { page, page_size: pageSize } },
    signal,
  });
  if (data === undefined) {
    throw toInvalidResponseError(response.status, true);
  }
  return data;
}

export async function saveRecipe(body: RecipeContent): Promise<Recipe> {
  const { data, response } = await bffClient.POST("/bff/recipes", { body });
  if (data === undefined) {
    throw toInvalidResponseError(response.status, true);
  }
  return data;
}

export async function getRecipe(recipeId: string, signal?: AbortSignal): Promise<Recipe> {
  const { data, response } = await bffClient.GET("/bff/recipes/{recipe_id}", {
    params: { path: { recipe_id: recipeId } },
    signal,
  });
  if (data === undefined) {
    throw toInvalidResponseError(response.status, true);
  }
  return data;
}

export async function deleteRecipe(recipeId: string): Promise<void> {
  await bffClient.DELETE("/bff/recipes/{recipe_id}", {
    params: { path: { recipe_id: recipeId } },
  });
}

export async function rateRecipe(recipeId: string, body: RatingInput): Promise<Rating> {
  const { data, response } = await bffClient.PUT("/bff/recipes/{recipe_id}/rating", {
    params: { path: { recipe_id: recipeId } },
    body,
  });
  if (data === undefined) {
    throw toInvalidResponseError(response.status, true);
  }
  return data;
}

export async function deleteRating(recipeId: string): Promise<void> {
  await bffClient.DELETE("/bff/recipes/{recipe_id}/rating", {
    params: { path: { recipe_id: recipeId } },
  });
}
