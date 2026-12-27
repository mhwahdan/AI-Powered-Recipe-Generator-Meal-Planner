import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { Link, useLocation, useNavigate, useParams } from "react-router";

import { getBootstrapUser } from "../api/bootstrap";
import { getErrorMessage, isNotFoundError, isRecipeInUseError } from "../api/errors";
import {
  deleteRecipe,
  getRecipe,
  recipeDetailQueryKey,
  recipesListKeyPrefix,
} from "../api/recipes";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { ConfirmDialog } from "../components/ConfirmDialog";
import { FormMessage } from "../components/FormMessage";
import { RecipeDetails } from "../components/RecipeDetails";
import { useConfirmDialog } from "../hooks/useConfirmDialog";
import { isValidUuid } from "../recipes/format";
import styles from "./RecipeDetailPage.module.css";

function getReturnListPath(state: unknown): string {
  if (typeof state === "object" && state !== null && "from" in state) {
    const candidate = (state as { from?: unknown }).from;
    if (
      typeof candidate === "string" &&
      (candidate === "/recipes" || candidate.startsWith("/recipes?"))
    ) {
      return candidate;
    }
  }
  return "/recipes";
}

function RecipeNotFoundCard({ backTo }: { backTo: string }) {
  return (
    <Card title="Recipe not found">
      <p>We couldn&apos;t find this recipe. It may have been deleted or doesn&apos;t exist.</p>
      <p>
        <Link to={backTo}>Back to saved recipes</Link>
      </p>
    </Card>
  );
}

export function RecipeDetailPage() {
  const { recipeId = "" } = useParams();
  const location = useLocation();
  const navigate = useNavigate();
  const queryClient = useQueryClient();

  const returnTo = getReturnListPath(location.state);
  const isValidId = isValidUuid(recipeId);
  const [isDeleted, setIsDeleted] = useState(false);

  const mountedRef = useRef(true);
  const dialog = useConfirmDialog();

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const {
    data: recipe,
    isPending,
    isError,
    error,
    isFetching,
    refetch,
  } = useQuery({
    queryKey: recipeDetailQueryKey(recipeId),
    queryFn: ({ signal }) => getRecipe(recipeId, signal),
    enabled: isValidId && !isDeleted,
  });

  const isNotFound = !isValidId || (isError && isNotFoundError(error));

  useEffect(() => {
    if (isNotFound) {
      document.title = "Recipe not found - Meal Planner";
    } else if (recipe) {
      document.title = `${recipe.title} - Meal Planner`;
    } else {
      document.title = "Recipe - Meal Planner";
    }
  }, [isNotFound, recipe]);

  function finishDeleteAndLeave(deletedId: string) {
    const detailKey = recipeDetailQueryKey(deletedId);
    if (mountedRef.current) {
      setIsDeleted(true);
      dialog.completeConfirm();
    }
    void queryClient.cancelQueries({ queryKey: detailKey });
    queryClient.removeQueries({ queryKey: detailKey });
    if (getBootstrapUser(queryClient) !== null) {
      queryClient.removeQueries({ queryKey: recipesListKeyPrefix, type: "inactive" });
      void queryClient.invalidateQueries({
        queryKey: recipesListKeyPrefix,
        refetchType: "active",
      });
    }
    if (mountedRef.current) {
      void navigate(returnTo, { replace: true });
    }
  }

  const deleteMutation = useMutation({
    mutationFn: deleteRecipe,
    onSuccess(_data, deletedId) {
      finishDeleteAndLeave(deletedId);
    },
    onError(err, deletedId) {
      if (isNotFoundError(err)) {
        finishDeleteAndLeave(deletedId);
        return;
      }
      if (!mountedRef.current) {
        return;
      }
      if (isRecipeInUseError(err)) {
        dialog.failConfirm(
          <span>
            A meal plan uses this recipe. Open the plan and choose &ldquo;Remove from plan&rdquo;
            there, then try deleting it again. <Link to="/meal-plans">Open meal plans</Link>
          </span>,
        );
        return;
      }
      dialog.failConfirm(getErrorMessage(err));
    },
  });

  function handleConfirmDelete() {
    if (!recipe || deleteMutation.isPending || !dialog.beginConfirm()) {
      return;
    }
    deleteMutation.mutate(recipe.id);
  }

  if (isNotFound) {
    return <RecipeNotFoundCard backTo={returnTo} />;
  }

  if (isPending || isDeleted) {
    return (
      <Card title="Recipe">
        <p className={styles.loading} role="status" aria-live="polite">
          <span className={styles.spinner} aria-hidden="true" />
          <span>Loading recipe...</span>
        </p>
      </Card>
    );
  }

  if (isError) {
    return (
      <Card title="Recipe">
        <div className={styles.errorState}>
          <FormMessage variant="error">{getErrorMessage(error)}</FormMessage>
          <div className={styles.actions}>
            <Button
              type="button"
              variant="primary"
              fullWidth={false}
              loading={isFetching}
              loadingLabel="Retrying..."
              onClick={() => void refetch()}
            >
              Try again
            </Button>
            <Link to={returnTo} className={styles.backLink}>
              Back to saved recipes
            </Link>
          </div>
        </div>
      </Card>
    );
  }

  const isDeleting = deleteMutation.isPending;

  return (
    <Card title={recipe.title}>
      <div className={styles.content}>
        <RecipeDetails recipe={recipe} headingLevel="h2" />

        <div className={styles.actions}>
          <Button
            type="button"
            variant="danger"
            fullWidth={false}
            buttonRef={dialog.triggerButtonRef}
            disabled={isDeleting}
            onClick={dialog.open}
          >
            Delete
          </Button>
          <Link to={returnTo} className={styles.backLink}>
            Back to saved recipes
          </Link>
        </div>
      </div>

      <ConfirmDialog
        dialogRef={dialog.dialogRef}
        cancelButtonRef={dialog.cancelButtonRef}
        titleId="delete-recipe-dialog-title"
        title="Delete recipe?"
        message={`Delete "${recipe.title}"? This can't be undone.`}
        confirmLabel="Delete recipe"
        loadingLabel="Deleting..."
        isBusy={isDeleting}
        error={dialog.error}
        errorRef={dialog.errorRef}
        onConfirm={handleConfirmDelete}
        onRequestClose={dialog.close}
        onCancel={dialog.handleCancel}
        onClose={dialog.handleClose}
      />
    </Card>
  );
}
