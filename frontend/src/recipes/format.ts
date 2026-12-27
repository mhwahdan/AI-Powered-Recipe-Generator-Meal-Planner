import type { Diet } from "../api/recipes";

export const MAX_INGREDIENTS = 30;
export const MAX_INGREDIENT_LENGTH = 60;
export const MIN_SERVINGS = 1;
export const MAX_SERVINGS = 12;
export const DEFAULT_SERVINGS = 2;
export const DEFAULT_RECIPE_COUNT = 3;
export const DEFAULT_PAGE_SIZE = 20;
export const MAX_PAGE = 10000;

export interface DietOption {
  value: Diet;
  label: string;
}

export const DIET_OPTIONS: readonly DietOption[] = [
  { value: "vegetarian", label: "Vegetarian" },
  { value: "vegan", label: "Vegan" },
  { value: "pescatarian", label: "Pescatarian" },
  { value: "gluten_free", label: "Gluten-free" },
  { value: "dairy_free", label: "Dairy-free" },
  { value: "nut_free", label: "Nut-free" },
  { value: "halal", label: "Halal" },
  { value: "kosher", label: "Kosher" },
  { value: "low_carb", label: "Low-carb" },
];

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

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const LEADING_STEP_NUMBER_RE = /^(?:step\s+)?\d+(?:\s*[.):]|\s+-)\s+/i;

export function formatDietLabel(diet: Diet): string {
  return DIET_LABELS[diet];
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
