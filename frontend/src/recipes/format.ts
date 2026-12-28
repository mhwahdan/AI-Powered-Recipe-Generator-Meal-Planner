import type { Diet } from "../api/recipes";

export const MAX_INGREDIENTS = 30;
export const MAX_INGREDIENT_LENGTH = 60;
export const MAX_NOTES_LENGTH = 500;
export const MIN_SERVINGS = 1;
export const MAX_SERVINGS = 12;
export const DEFAULT_SERVINGS = 2;
export const DEFAULT_RECIPE_COUNT = 3;
export const DEFAULT_PAGE_SIZE = 20;
export const MAX_PAGE = 10000;
export const MAX_RATING_COMMENT_LENGTH = 1000;
export const RATING_STARS = [1, 2, 3, 4, 5] as const;

export const RECIPE_CRITERIA_FIELDS = [
  "ingredients",
  "dietary_preferences",
  "notes",
  "servings",
] as const;
export type RecipeCriteriaField = (typeof RECIPE_CRITERIA_FIELDS)[number];

export interface RecipeCriteriaValues {
  ingredients: string[];
  dietary_preferences: Diet[];
  notes: string | null;
  servings: number;
}

export interface DietOption {
  value: Diet;
  label: string;
}

const DIET_LABELS: Record<Diet, string> = {
  vegetarian: "Vegetarian",
  vegan: "Vegan",
  pescatarian: "Pescatarian",
  gluten_free: "Gluten-free",
  dairy_free: "Dairy-free",
  nut_free: "Nut-free",
  halal: "Halal",
  kosher: "Kosher",
  low_carb: "Low-carb",
};

export const DIET_OPTIONS: readonly DietOption[] = (
  Object.entries(DIET_LABELS) as [Diet, string][]
).map(([value, label]) => ({ value, label }));

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const LEADING_STEP_NUMBER_RE = /^(?:step\s+)?\d+(?:\s*[.):]|\s+-)\s+/i;

export function formatDietLabel(diet: Diet): string {
  return DIET_LABELS[diet];
}

export function formatDietName(name: string): string {
  return Object.hasOwn(DIET_LABELS, name) ? DIET_LABELS[name as Diet] : name;
}

export function formatStarOptionLabel(stars: number): string {
  return stars === 1 ? "1 star" : `${stars} stars`;
}

export function formatStarRatingText(stars: number): string {
  return `${stars} out of 5 stars`;
}

export function formatAverageRating(average: number | null): string {
  return average === null ? "No ratings yet" : `${average.toFixed(1)} out of 5`;
}

export type IngredientCheckResult =
  | { kind: "empty" }
  | { kind: "duplicate" }
  | { kind: "error"; message: string }
  | { kind: "add"; value: string };

export function validateNewIngredient(
  rawValue: string,
  existing: readonly string[],
): IngredientCheckResult {
  const trimmed = rawValue.trim();
  if (trimmed === "") {
    return { kind: "empty" };
  }
  if (trimmed.length > MAX_INGREDIENT_LENGTH) {
    return {
      kind: "error",
      message: `Use at most ${MAX_INGREDIENT_LENGTH} characters per ingredient.`,
    };
  }
  const lower = trimmed.toLowerCase();
  if (existing.some((item) => item.toLowerCase() === lower)) {
    return { kind: "duplicate" };
  }
  if (existing.length >= MAX_INGREDIENTS) {
    return {
      kind: "error",
      message: `You can add at most ${MAX_INGREDIENTS} ingredients.`,
    };
  }
  return { kind: "add", value: trimmed };
}

export function parseServings(raw: string): number | null {
  const trimmed = raw.trim();
  if (!/^[1-9]\d*$/.test(trimmed)) {
    return null;
  }
  const value = Number.parseInt(trimmed, 10);
  if (value < MIN_SERVINGS || value > MAX_SERVINGS) {
    return null;
  }
  return value;
}

export function formatDuration(minutes: number | null): string | null {
  if (minutes === null) {
    return null;
  }
  if (minutes < 60) {
    return `${minutes} min`;
  }
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  return rest === 0 ? `${hours} hr` : `${hours} hr ${rest} min`;
}

export function formatServings(servings: number): string {
  return servings === 1 ? "1 serving" : `${servings} servings`;
}

const calorieFormatter = new Intl.NumberFormat("en-US");

export function formatCalories(calories: number): string {
  return `About ${calorieFormatter.format(calories)} kcal`;
}

export function parseInstructionSteps(instructions: string): string[] {
  return instructions
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line.length > 0)
    .map((line) => line.replace(LEADING_STEP_NUMBER_RE, "").trim())
    .filter((line) => line.length > 0);
}

export function isValidUuid(value: string): boolean {
  return UUID_RE.test(value);
}

export function parsePageParam(rawPage: string | null): number {
  if (rawPage === null || !/^[1-9]\d*$/.test(rawPage)) {
    return 1;
  }
  const parsed = Number.parseInt(rawPage, 10);
  if (!Number.isSafeInteger(parsed) || parsed < 1) {
    return 1;
  }
  return Math.min(parsed, MAX_PAGE);
}

const shortDateFormatter = new Intl.DateTimeFormat(undefined, {
  year: "numeric",
  month: "short",
  day: "numeric",
});

export function formatShortDate(isoTimestamp: string): string {
  const parsed = new Date(isoTimestamp);
  if (Number.isNaN(parsed.getTime())) {
    return "";
  }
  return shortDateFormatter.format(parsed);
}
