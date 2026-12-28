import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router";

import { getBootstrapUser } from "../api/bootstrap";
import { refreshQueryPrefix, setDraft } from "../api/cache";
import { getErrorMessage, isAbortError } from "../api/errors";
import {
  type Inspiration,
  type RecipeContent,
  recipeDetailQueryKey,
  recipesListKeyPrefix,
  saveRecipe,
} from "../api/recipes";
import { statsQueryKey } from "../api/stats";
import { useDraftState } from "../hooks/useDraftState";
import { Button } from "./Button";
import { FormMessage } from "./FormMessage";
import { RecipeDetails } from "./RecipeDetails";
import styles from "./GeneratedRecipeCard.module.css";

export interface GeneratedRecipeCardProps {
  recipe: RecipeContent;
  /** Unique name under which the saved recipe's ID is kept while the user visits other pages. */
  draftName: string;
  inspiredBy?: readonly Inspiration[];
}

export function GeneratedRecipeCard({
  recipe,
  draftName,
  inspiredBy = [],
}: GeneratedRecipeCardProps) {
  const queryClient = useQueryClient();
  const [savedId, setSavedId] = useDraftState<string | null>(draftName, null);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [saveFocusCount, setSaveFocusCount] = useState(0);
  const [errorFocusCount, setErrorFocusCount] = useState(0);

  const mountedRef = useRef(true);
  const savingRef = useRef(false);
  const viewLinkRef = useRef<HTMLAnchorElement>(null);
  const saveErrorRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      savingRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (saveFocusCount > 0) {
      viewLinkRef.current?.focus();
    }
  }, [saveFocusCount]);

  useEffect(() => {
    if (errorFocusCount > 0) {
      saveErrorRef.current?.focus();
    }
  }, [errorFocusCount]);

  const saveMutation = useMutation({
    mutationFn: saveRecipe,
    onSuccess(saved) {
      if (getBootstrapUser(queryClient) === null) {
        savingRef.current = false;
        return;
      }
      queryClient.setQueryData(recipeDetailQueryKey(saved.id), saved);
      refreshQueryPrefix(queryClient, recipesListKeyPrefix);
      refreshQueryPrefix(queryClient, statsQueryKey);
      // Also when the user has left the page, so that they can't save the recipe twice.
      setDraft(queryClient, draftName, saved.id);
      if (!mountedRef.current) {
        return;
      }
      savingRef.current = false;
      setSavedId(saved.id);
      setSaveError(null);
      setSaveFocusCount((count) => count + 1);
    },
    onError(error) {
      savingRef.current = false;
      if (!mountedRef.current || isAbortError(error)) {
        return;
      }
      setSaveError(getErrorMessage(error));
      setErrorFocusCount((count) => count + 1);
    },
  });

  function handleSave() {
    if (savingRef.current || saveMutation.isPending || savedId !== null) {
      return;
    }
    savingRef.current = true;
    setSaveError(null);
    const payload: RecipeContent =
      inspiredBy.length > 0 ? { ...recipe, inspired_by: [...inspiredBy] } : recipe;
    saveMutation.mutate(payload);
  }

  return (
    <article className={styles.recipeCard}>
      <h3 className={styles.recipeTitle}>{recipe.title}</h3>
      <RecipeDetails recipe={recipe} headingLevel="h4" />

      {saveError ? (
        <FormMessage variant="error" messageRef={saveErrorRef}>
          {saveError}
        </FormMessage>
      ) : null}

      <div className={styles.recipeActions}>
        {savedId ? (
          <Link ref={viewLinkRef} to={`/recipes/${savedId}`} className={styles.savedLink}>
            View saved recipe
          </Link>
        ) : (
          <Button
            type="button"
            variant="primary"
            fullWidth={false}
            disabled={saveMutation.isPending}
            loading={saveMutation.isPending}
            loadingLabel="Saving..."
            ariaLabel={`Save ${recipe.title}`}
            onClick={handleSave}
          >
            Save
          </Button>
        )}
      </div>
    </article>
  );
}
