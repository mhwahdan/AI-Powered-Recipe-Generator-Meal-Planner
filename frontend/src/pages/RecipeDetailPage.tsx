import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type SyntheticEvent, useEffect, useRef, useState } from "react";
import { Link, useLocation, useNavigate, useParams } from "react-router";

import { ApiError, getErrorMessage } from "../api/errors";
import { deleteRecipe, getRecipe, recipeDetailQueryKey, recipesKeyPrefix } from "../api/recipes";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { FormMessage } from "../components/FormMessage";
import { RecipeDetails } from "../components/RecipeDetails";
import { isValidUuid } from "../recipes/format";
import styles from "./RecipeDetailPage.module.css";

function isRecipeNotFoundError(error: unknown): boolean {
  return error instanceof ApiError && (error.code === "not_found" || error.status === 404);
}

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
  const [deleteError, setDeleteError] = useState<string | null>(null);

  const deleteButtonRef = useRef<HTMLButtonElement>(null);
  const dialogRef = useRef<HTMLDialogElement>(null);
  const cancelButtonRef = useRef<HTMLButtonElement>(null);
  const deletingRef = useRef(false);
  const completedDeleteRef = useRef(false);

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

  const isNotFound = !isValidId || (isError && isRecipeNotFoundError(error));

  useEffect(() => {
    if (isNotFound) {
      document.title = "Recipe not found - Meal Planner";
    } else if (recipe) {
      document.title = `${recipe.title} - Meal Planner`;
    } else {
      document.title = "Recipe - Meal Planner";
    }
  }, [isNotFound, recipe]);

  function finishDeleteAndLeave() {
    completedDeleteRef.current = true;
    deletingRef.current = false;
    setIsDeleted(true);
    void queryClient.cancelQueries({ queryKey: recipesKeyPrefix });
    queryClient.removeQueries({ queryKey: recipesKeyPrefix });
    dialogRef.current?.close();
    void navigate(returnTo, { replace: true });
  }

  const deleteMutation = useMutation({
    mutationFn: deleteRecipe,
    onSuccess() {
      finishDeleteAndLeave();
    },
    onError(err) {
      deletingRef.current = false;
      if (isRecipeNotFoundError(err)) {
        finishDeleteAndLeave();
        return;
      }
      setDeleteError(getErrorMessage(err));
    },
  });

  function openDeleteDialog() {
    setDeleteError(null);
    dialogRef.current?.showModal();
    cancelButtonRef.current?.focus();
  }

  function closeDeleteDialog() {
    if (deletingRef.current || deleteMutation.isPending) {
      return;
    }
    dialogRef.current?.close();
  }

  function handleDialogCancel(event: SyntheticEvent<HTMLDialogElement>) {
    if (deletingRef.current || deleteMutation.isPending) {
      event.preventDefault();
    }
  }

  function handleDialogClose() {
    setDeleteError(null);
    if (!completedDeleteRef.current) {
      deleteButtonRef.current?.focus();
    }
  }

  function handleConfirmDelete() {
    if (deletingRef.current || deleteMutation.isPending || !recipe) {
      return;
    }
    deletingRef.current = true;
    setDeleteError(null);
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
            buttonRef={deleteButtonRef}
            disabled={isDeleting}
            onClick={openDeleteDialog}
          >
            Delete
          </Button>
          <Link to={returnTo} className={styles.backLink}>
            Back to saved recipes
          </Link>
        </div>
      </div>

      <dialog
        ref={dialogRef}
        aria-labelledby="delete-recipe-dialog-title"
        className={styles.dialog}
        onCancel={handleDialogCancel}
        onClose={handleDialogClose}
      >
        <div className={styles.dialogBody}>
          <h2 id="delete-recipe-dialog-title" className={styles.dialogTitle}>
            Delete recipe?
          </h2>
          <p className={styles.dialogText}>
            Delete &ldquo;{recipe.title}&rdquo;? This can&apos;t be undone.
          </p>

          {deleteError ? <FormMessage variant="error">{deleteError}</FormMessage> : null}

          <div className={styles.dialogActions}>
            <Button
              type="button"
              variant="secondary"
              fullWidth={false}
              buttonRef={cancelButtonRef}
              disabled={isDeleting}
              onClick={closeDeleteDialog}
            >
              Cancel
            </Button>
            <Button
              type="button"
              variant="danger"
              fullWidth={false}
              disabled={isDeleting}
              loading={isDeleting}
              loadingLabel="Deleting..."
              onClick={handleConfirmDelete}
            >
              Delete recipe
            </Button>
          </div>
        </div>
      </dialog>
    </Card>
  );
}
