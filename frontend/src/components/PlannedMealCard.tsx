import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { Link, useNavigate } from "react-router";

import { getBootstrapUser } from "../api/bootstrap";
import { refreshQueryPrefix } from "../api/cache";
import { getErrorMessage, getGenerationErrorMessage, isAbortError } from "../api/errors";
import {
  type MealPlanWeek,
  type MealSlot,
  type PlannedMeal,
  createEntryRecipe,
  mealPlanDetailQueryKey,
  unlinkEntryRecipe,
  updateMealRecipeInWeek,
} from "../api/mealPlans";
import { recipeDetailQueryKey, recipesListKeyPrefix } from "../api/recipes";
import { statsQueryKey } from "../api/stats";
import { formatCalories } from "../recipes/format";
import { Button } from "./Button";
import { FormMessage } from "./FormMessage";
import styles from "./PlannedMealCard.module.css";

const SLOT_LABELS: Record<MealSlot, string> = {
  breakfast: "Breakfast",
  lunch: "Lunch",
  dinner: "Dinner",
};

export interface PlannedMealCardProps {
  planId: string;
  day: number;
  slot: MealSlot;
  meal: PlannedMeal;
}

export function PlannedMealCard({ planId, day, slot, meal }: PlannedMealCardProps) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();

  const [actionError, setActionError] = useState<string | null>(null);
  const [errorFocusCount, setErrorFocusCount] = useState(0);
  const [focusGetRecipeCount, setFocusGetRecipeCount] = useState(0);

  const mountedRef = useRef(true);
  const busyRef = useRef(false);
  const errorRef = useRef<HTMLDivElement>(null);
  const getRecipeButtonRef = useRef<HTMLButtonElement>(null);

  const slotLabel = SLOT_LABELS[slot];
  const mealDescriptor = `Day ${day} ${slotLabel}, ${meal.title}`;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      busyRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (errorFocusCount > 0) {
      errorRef.current?.focus();
    }
  }, [errorFocusCount]);

  useEffect(() => {
    if (focusGetRecipeCount > 0) {
      getRecipeButtonRef.current?.focus();
    }
  }, [focusGetRecipeCount]);

  const createRecipeMutation = useMutation({
    mutationFn: () => createEntryRecipe(planId, meal.entry_id),
    onSuccess(recipe) {
      busyRef.current = false;
      if (getBootstrapUser(queryClient) === null) {
        return;
      }
      queryClient.setQueryData(recipeDetailQueryKey(recipe.id), recipe);
      refreshQueryPrefix(queryClient, recipesListKeyPrefix);
      refreshQueryPrefix(queryClient, statsQueryKey);
      queryClient.setQueryData<MealPlanWeek>(mealPlanDetailQueryKey(planId), (current) =>
        current ? updateMealRecipeInWeek(current, meal.entry_id, recipe.id) : current,
      );
      if (!mountedRef.current) {
        return;
      }
      setActionError(null);
      void navigate(`/recipes/${recipe.id}`);
    },
    onError(error) {
      busyRef.current = false;
      if (!mountedRef.current || isAbortError(error)) {
        return;
      }
      setActionError(getGenerationErrorMessage(error));
      setErrorFocusCount((count) => count + 1);
    },
  });

  const unlinkMutation = useMutation({
    mutationFn: () => unlinkEntryRecipe(planId, meal.entry_id),
    onSuccess() {
      busyRef.current = false;
      if (getBootstrapUser(queryClient) === null) {
        return;
      }
      queryClient.setQueryData<MealPlanWeek>(mealPlanDetailQueryKey(planId), (current) =>
        current ? updateMealRecipeInWeek(current, meal.entry_id, null) : current,
      );
      if (!mountedRef.current) {
        return;
      }
      setActionError(null);
      setFocusGetRecipeCount((count) => count + 1);
    },
    onError(error) {
      busyRef.current = false;
      if (!mountedRef.current || isAbortError(error)) {
        return;
      }
      setActionError(getErrorMessage(error));
      setErrorFocusCount((count) => count + 1);
    },
  });

  const isCreating = createRecipeMutation.isPending;
  const isRemoving = unlinkMutation.isPending;

  function handleGetFullRecipe() {
    if (busyRef.current || isCreating || isRemoving || meal.recipe_id !== null) {
      return;
    }
    busyRef.current = true;
    setActionError(null);
    createRecipeMutation.mutate();
  }

  function handleRemoveFromPlan() {
    if (busyRef.current || isCreating || isRemoving || meal.recipe_id === null) {
      return;
    }
    busyRef.current = true;
    setActionError(null);
    unlinkMutation.mutate();
  }

  return (
    <article className={styles.mealCard}>
      <h3 className={styles.slotLabel}>{slotLabel}</h3>
      <p className={styles.mealTitle}>{meal.title}</p>
      <p className={styles.mealDescription}>{meal.description}</p>
      {meal.calories_per_serving ? (
        <p className={styles.mealCalories}>{formatCalories(meal.calories_per_serving)}</p>
      ) : null}

      {actionError ? (
        <FormMessage variant="error" messageRef={errorRef}>
          {actionError}
        </FormMessage>
      ) : null}

      <div className={styles.actions}>
        {meal.recipe_id ? (
          <>
            <Link
              to={`/recipes/${meal.recipe_id}`}
              aria-label={`View recipe for ${mealDescriptor}`}
              className={styles.viewLink}
            >
              View recipe
            </Link>
            <Button
              type="button"
              variant="secondary"
              fullWidth={false}
              disabled={isRemoving}
              loading={isRemoving}
              loadingLabel="Removing..."
              ariaLabel={`Remove from plan for ${mealDescriptor}`}
              onClick={handleRemoveFromPlan}
            >
              Remove from plan
            </Button>
          </>
        ) : (
          <Button
            type="button"
            variant="primary"
            fullWidth={false}
            buttonRef={getRecipeButtonRef}
            disabled={isCreating}
            loading={isCreating}
            loadingLabel="Loading recipe..."
            ariaLabel={`Get full recipe for ${mealDescriptor}`}
            onClick={handleGetFullRecipe}
          >
            Get full recipe
          </Button>
        )}
      </div>
    </article>
  );
}
