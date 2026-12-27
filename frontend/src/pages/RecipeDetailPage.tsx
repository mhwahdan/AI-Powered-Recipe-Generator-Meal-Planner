import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState, type Ref } from "react";
import { Link, useLocation, useNavigate, useParams } from "react-router";

import { getBootstrapUser } from "../api/bootstrap";
import { isSameSignedInUser, refreshQueryPrefix } from "../api/cache";
import { getErrorMessage, isNotFoundError, isRecipeInUseError } from "../api/errors";
import {
  deleteRecipe,
  getRecipe,
  recipeDetailQueryKey,
  recipesListKeyPrefix,
} from "../api/recipes";
import { statsQueryKey } from "../api/stats";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { ConfirmDialog } from "../components/ConfirmDialog";
import { ErrorState } from "../components/ErrorState";
import { RecipeDetails } from "../components/RecipeDetails";
import { RecipeInspiration } from "../components/RecipeInspiration";
import { RecipeRatingForm } from "../components/RecipeRatingForm";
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

function RecipeNotFoundCard({
  backTo,
  headingRef,
}: {
  backTo: string;
  headingRef?: Ref<HTMLHeadingElement>;
}) {
  return (
    <Card title="Recipe not found" headingRef={headingRef}>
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
  const [notFoundRecipeId, setNotFoundRecipeId] = useState<string | null>(null);

  const mountedRef = useRef(true);
  const headingRef = useRef<HTMLHeadingElement>(null);
  const notFoundHeadingRef = useRef<HTMLHeadingElement>(null);
  const focusAfterRetryRef = useRef(false);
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
    errorUpdatedAt,
    isFetching,
    refetch,
  } = useQuery({
    queryKey: recipeDetailQueryKey(recipeId),
    queryFn: ({ signal }) => getRecipe(recipeId, signal),
    enabled: isValidId && !isDeleted,
  });

  const isNotFound =
    !isValidId || notFoundRecipeId === recipeId || (isError && isNotFoundError(error));

  useEffect(() => {
    if (notFoundRecipeId === recipeId) {
      notFoundHeadingRef.current?.focus();
    }
  }, [notFoundRecipeId, recipeId]);

  useEffect(() => {
    if (!focusAfterRetryRef.current || isPending || isFetching) {
      return;
    }
    if (isNotFound) {
      focusAfterRetryRef.current = false;
      notFoundHeadingRef.current?.focus();
    } else if (!isError && recipe) {
      focusAfterRetryRef.current = false;
      headingRef.current?.focus();
    }
  }, [isPending, isFetching, isError, isNotFound, recipe]);

  function handleRetry() {
    focusAfterRetryRef.current = true;
    void refetch();
  }

  useEffect(() => {
    if (isNotFound) {
      document.title = "Recipe not found - Meal Planner";
    } else if (recipe) {
      document.title = `${recipe.title} - Meal Planner`;
    } else {
      document.title = "Recipe - Meal Planner";
    }
  }, [isNotFound, recipe]);

  function finishDeleteAndLeave(deletedId: string, startedUserId: string | null) {
    const detailKey = recipeDetailQueryKey(deletedId);
    if (mountedRef.current) {
      setIsDeleted(true);
      dialog.completeConfirm();
    }
    if (isSameSignedInUser(queryClient, startedUserId)) {
      void queryClient.cancelQueries({ queryKey: detailKey });
      queryClient.removeQueries({ queryKey: detailKey });
      refreshQueryPrefix(queryClient, recipesListKeyPrefix);
      refreshQueryPrefix(queryClient, statsQueryKey);
    }
    if (mountedRef.current) {
      void navigate(returnTo, { replace: true });
    }
  }

  const deleteMutation = useMutation({
    mutationFn: ({ deletedId }: { deletedId: string; startedUserId: string | null }) =>
      deleteRecipe(deletedId),
    onSuccess(_data, { deletedId, startedUserId }) {
      finishDeleteAndLeave(deletedId, startedUserId);
    },
    onError(err, { deletedId, startedUserId }) {
      if (isNotFoundError(err)) {
        finishDeleteAndLeave(deletedId, startedUserId);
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
    deleteMutation.mutate({
      deletedId: recipe.id,
      startedUserId: getBootstrapUser(queryClient)?.id ?? null,
    });
  }

  if (isNotFound) {
    return <RecipeNotFoundCard backTo={returnTo} headingRef={notFoundHeadingRef} />;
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
        <ErrorState
          error={error}
          isRetrying={isFetching}
          errorUpdatedAt={errorUpdatedAt}
          onRetry={handleRetry}
          secondaryAction={
            <Link to={returnTo} className={styles.backLink}>
              Back to saved recipes
            </Link>
          }
        />
      </Card>
    );
  }

  const isDeleting = deleteMutation.isPending;

  return (
    <Card title={recipe.title} headingRef={headingRef}>
      <div className={styles.content}>
        <p className={styles.allergyNote} role="note">
          This recipe is AI-generated. Always check the ingredients if you have food allergies or
          dietary restrictions.
        </p>

        <RecipeDetails recipe={recipe} headingLevel="h2" />

        <RecipeInspiration inspiredBy={recipe.inspired_by} headingLevel="h2" />

        <RecipeRatingForm
          key={recipe.id}
          recipeId={recipe.id}
          rating={recipe.rating}
          onRecipeNotFound={() => setNotFoundRecipeId(recipe.id)}
        />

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
