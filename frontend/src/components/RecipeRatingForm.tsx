import { useMutation, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useEffect, useRef, useState } from "react";

import { getBootstrapUser } from "../api/bootstrap";
import { isSameSignedInUser, refreshQueryPrefix } from "../api/cache";
import { isAbortError, isNotFoundError } from "../api/errors";
import {
  type Rating,
  type Recipe,
  deleteRating,
  rateRecipe,
  recipeDetailQueryKey,
  recipesListKeyPrefix,
} from "../api/recipes";
import { statsQueryKey } from "../api/stats";
import { useFormErrors } from "../hooks/useFormErrors";
import { MAX_RATING_COMMENT_LENGTH, formatStarRatingText } from "../recipes/format";
import { Button } from "./Button";
import { FormMessage } from "./FormMessage";
import { StarRatingInput } from "./StarRatingInput";
import styles from "./RecipeRatingForm.module.css";

const RATING_FIELDS = ["stars", "comment"] as const;

interface RemoveRatingVars {
  targetRecipeId: string;
  startedUserId: string | null;
}

interface SaveRatingVars extends RemoveRatingVars {
  stars: number;
  comment: string | null;
}

export interface RecipeRatingFormProps {
  recipeId: string;
  rating: Rating | null;
  onRecipeNotFound: () => void;
}

export function RecipeRatingForm({ recipeId, rating, onRecipeNotFound }: RecipeRatingFormProps) {
  const queryClient = useQueryClient();
  const [selectedStars, setSelectedStars] = useState<number | null>(rating?.stars ?? null);
  const [comment, setComment] = useState(rating?.comment ?? "");
  const [statusMessage, setStatusMessage] = useState("");
  const [focusTarget, setFocusTarget] = useState<{
    kind: "stars" | "comment" | "save";
    n: number;
  } | null>(null);

  const mountedRef = useRef(true);
  const busyRef = useRef(false);
  const firstStarRef = useRef<HTMLInputElement | null>(null);
  const commentRef = useRef<HTMLTextAreaElement | null>(null);
  const saveButtonRef = useRef<HTMLButtonElement | null>(null);
  const handledFocusNRef = useRef(0);

  const {
    fieldErrors,
    formError,
    fieldRefs,
    formErrorRef,
    beginSubmit,
    finishSubmit,
    setFieldError,
    clearErrors,
    handleError,
  } = useFormErrors(RATING_FIELDS);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      busyRef.current = false;
    };
  }, []);

  function applyRatingCache(nextRating: Rating | null, startedUserId: string | null) {
    if (!isSameSignedInUser(queryClient, startedUserId)) return;
    queryClient.setQueryData<Recipe>(recipeDetailQueryKey(recipeId), (current) =>
      current ? { ...current, rating: nextRating } : current,
    );
    refreshQueryPrefix(queryClient, recipesListKeyPrefix);
    refreshQueryPrefix(queryClient, statsQueryKey);
  }

  function handleMutationError(err: unknown, startedUserId: string | null) {
    busyRef.current = false;
    if (isNotFoundError(err)) {
      if (isSameSignedInUser(queryClient, startedUserId)) {
        const detailKey = recipeDetailQueryKey(recipeId);
        void queryClient.cancelQueries({ queryKey: detailKey });
        queryClient.removeQueries({ queryKey: detailKey });
        refreshQueryPrefix(queryClient, recipesListKeyPrefix);
        refreshQueryPrefix(queryClient, statsQueryKey);
      }
      if (mountedRef.current) onRecipeNotFound();
      return;
    }
    if (!mountedRef.current || isAbortError(err)) {
      finishSubmit();
      return;
    }
    setStatusMessage("");
    handleError(err, RATING_FIELDS);
  }

  const saveMutation = useMutation({
    mutationFn: ({ targetRecipeId, stars, comment: text }: SaveRatingVars) =>
      rateRecipe(targetRecipeId, { stars, comment: text }),
    onSuccess(saved, { startedUserId }) {
      busyRef.current = false;
      finishSubmit();
      applyRatingCache(saved, startedUserId);
      if (!mountedRef.current) return;
      setSelectedStars(saved.stars);
      setComment(saved.comment ?? "");
      clearErrors();
      setStatusMessage(`Rating saved: ${formatStarRatingText(saved.stars)}.`);
      setFocusTarget((prev) => ({ kind: "save", n: (prev?.n ?? 0) + 1 }));
    },
    onError: (err, { startedUserId }) => handleMutationError(err, startedUserId),
  });

  const removeMutation = useMutation({
    mutationFn: ({ targetRecipeId }: RemoveRatingVars) => deleteRating(targetRecipeId),
    onSuccess(_data, { startedUserId }) {
      busyRef.current = false;
      finishSubmit();
      applyRatingCache(null, startedUserId);
      if (!mountedRef.current) return;
      setSelectedStars(null);
      setComment("");
      clearErrors();
      setStatusMessage("Rating removed.");
      setFocusTarget((prev) => ({ kind: "stars", n: (prev?.n ?? 0) + 1 }));
    },
    onError: (err, { startedUserId }) => handleMutationError(err, startedUserId),
  });

  const isSaving = saveMutation.isPending;
  const isRemoving = removeMutation.isPending;
  const isBusy = isSaving || isRemoving;

  useEffect(() => {
    if (!focusTarget || handledFocusNRef.current === focusTarget.n) return;
    if (focusTarget.kind === "save") {
      if (isBusy) return;
      handledFocusNRef.current = focusTarget.n;
      const active = document.activeElement;
      if (active === null || active === document.body) {
        saveButtonRef.current?.focus();
      }
      return;
    }
    handledFocusNRef.current = focusTarget.n;
    if (focusTarget.kind === "stars") firstStarRef.current?.focus();
    else commentRef.current?.focus();
  }, [focusTarget, isBusy]);

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busyRef.current || isBusy) return;
    setStatusMessage("");
    clearErrors();
    if (selectedStars === null) {
      setFieldError("stars", "Choose a star rating from 1 to 5.");
      setFocusTarget((prev) => ({ kind: "stars", n: (prev?.n ?? 0) + 1 }));
      return;
    }
    const trimmed = comment.trim();
    if (trimmed.length > MAX_RATING_COMMENT_LENGTH) {
      setFieldError("comment", `Use at most ${MAX_RATING_COMMENT_LENGTH} characters.`);
      setFocusTarget((prev) => ({ kind: "comment", n: (prev?.n ?? 0) + 1 }));
      return;
    }
    if (!beginSubmit(isBusy)) return;
    busyRef.current = true;
    saveMutation.mutate({
      targetRecipeId: recipeId,
      stars: selectedStars,
      comment: trimmed === "" ? null : trimmed,
      startedUserId: getBootstrapUser(queryClient)?.id ?? null,
    });
  }

  function handleRemove() {
    if (busyRef.current || isBusy || rating === null) return;
    busyRef.current = true;
    setStatusMessage("");
    clearErrors();
    removeMutation.mutate({
      targetRecipeId: recipeId,
      startedUserId: getBootstrapUser(queryClient)?.id ?? null,
    });
  }

  const commentErrorId = fieldErrors.comment ? "recipe-rating-comment-error" : undefined;
  const commentDescribedBy = [commentErrorId, "recipe-rating-comment-hint"]
    .filter(Boolean)
    .join(" ");
  const liveMessage = isSaving
    ? "Saving rating..."
    : isRemoving
      ? "Removing rating..."
      : statusMessage;

  return (
    <section className={styles.section} aria-labelledby="recipe-rating-heading">
      <h2 id="recipe-rating-heading" className={styles.heading}>
        Rating
      </h2>
      <div role="status" aria-live="polite" className={liveMessage ? styles.status : styles.srOnly}>
        {liveMessage}
      </div>
      <form className={styles.form} onSubmit={handleSubmit} noValidate>
        {formError ? (
          <FormMessage variant="error" messageRef={formErrorRef}>
            {formError}
          </FormMessage>
        ) : null}
        <StarRatingInput
          selectedStars={selectedStars}
          disabled={isBusy}
          error={fieldErrors.stars}
          firstStarRef={firstStarRef}
          registerStarsFieldRef={fieldRefs.stars}
          onChange={(star) => {
            setSelectedStars(star);
            setFieldError("stars", undefined);
          }}
        />
        <div className={styles.field}>
          <label htmlFor="recipe-rating-comment" className={styles.commentLabel}>
            Comment (optional)
          </label>
          <p id="recipe-rating-comment-hint" className={styles.hint}>
            Up to {MAX_RATING_COMMENT_LENGTH} characters. ({comment.length} /{" "}
            {MAX_RATING_COMMENT_LENGTH})
          </p>
          <textarea
            ref={(el) => {
              commentRef.current = el;
              fieldRefs.comment(el);
            }}
            id="recipe-rating-comment"
            name="comment"
            rows={3}
            disabled={isBusy}
            value={comment}
            onChange={(event) => {
              setComment(event.target.value);
              setFieldError("comment", undefined);
            }}
            aria-invalid={fieldErrors.comment ? true : undefined}
            aria-describedby={commentDescribedBy}
            className={
              fieldErrors.comment ? `${styles.textarea} ${styles.textareaInvalid}` : styles.textarea
            }
          />
          {fieldErrors.comment ? (
            <p id={commentErrorId} className={styles.error}>
              {fieldErrors.comment}
            </p>
          ) : null}
        </div>
        <div className={styles.actions}>
          <Button
            type="submit"
            variant="primary"
            fullWidth={false}
            buttonRef={saveButtonRef}
            disabled={isBusy}
            loading={isSaving}
            loadingLabel="Saving..."
          >
            Save rating
          </Button>
          {rating !== null ? (
            <Button
              type="button"
              variant="secondary"
              fullWidth={false}
              disabled={isBusy}
              loading={isRemoving}
              loadingLabel="Removing..."
              onClick={handleRemove}
            >
              Remove rating
            </Button>
          ) : null}
        </div>
      </form>
    </section>
  );
}
