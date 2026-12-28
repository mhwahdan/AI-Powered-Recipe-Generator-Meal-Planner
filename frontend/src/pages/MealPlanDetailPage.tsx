import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type Ref, useEffect, useRef, useState } from "react";
import { Link, useLocation, useNavigate, useParams } from "react-router";

import { getBootstrapUser } from "../api/bootstrap";
import { isSameSignedInUser, refreshQueryPrefix } from "../api/cache";
import { getErrorMessage, isNotFoundError } from "../api/errors";
import {
  deleteMealPlan,
  getMealPlanWeek,
  mealPlanDetailQueryKey,
  mealPlansListKeyPrefix,
} from "../api/mealPlans";
import { statsQueryKey } from "../api/stats";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { ConfirmDialog } from "../components/ConfirmDialog";
import { ErrorState } from "../components/ErrorState";
import { PlannedMealCard } from "../components/PlannedMealCard";
import { useConfirmDialog } from "../hooks/useConfirmDialog";
import { useRetryFocus } from "../hooks/useRetryFocus";
import {
  formatCalories,
  formatDietLabel,
  formatServings,
  formatShortDate,
  isValidUuid,
} from "../recipes/format";
import styles from "./MealPlanDetailPage.module.css";

function getReturnListPath(state: unknown): string {
  if (typeof state === "object" && state !== null && "from" in state) {
    const candidate = (state as { from?: unknown }).from;
    if (
      typeof candidate === "string" &&
      (candidate === "/meal-plans" || candidate.startsWith("/meal-plans?"))
    ) {
      return candidate;
    }
  }
  return "/meal-plans";
}

function shouldFocusHeading(state: unknown): boolean {
  return (
    typeof state === "object" &&
    state !== null &&
    "focusHeading" in state &&
    (state as { focusHeading?: unknown }).focusHeading === true
  );
}

function stripFocusHeading(state: unknown): unknown {
  if (typeof state !== "object" || state === null) {
    return state;
  }
  const next = { ...(state as Record<string, unknown>) };
  delete next.focusHeading;
  return Object.keys(next).length > 0 ? next : null;
}

function MealPlanNotFoundCard({
  backTo,
  headingRef,
}: {
  backTo: string;
  headingRef?: Ref<HTMLHeadingElement>;
}) {
  return (
    <Card title="Meal plan not found" headingRef={headingRef}>
      <p>We couldn&apos;t find this meal plan. It may have been deleted or doesn&apos;t exist.</p>
      <p>
        <Link to={backTo}>Back to meal plans</Link>
      </p>
    </Card>
  );
}

export function MealPlanDetailPage() {
  const { planId = "" } = useParams();
  const location = useLocation();
  const navigate = useNavigate();
  const queryClient = useQueryClient();

  const returnTo = getReturnListPath(location.state);
  const isValidId = isValidUuid(planId);
  const [isDeleted, setIsDeleted] = useState(false);

  const mountedRef = useRef(true);
  const headingRef = useRef<HTMLHeadingElement>(null);
  const notFoundHeadingRef = useRef<HTMLHeadingElement>(null);
  const handledAutoFocusKeyRef = useRef<string | null>(null);
  const dialog = useConfirmDialog();

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const {
    data: plan,
    isPending,
    isError,
    error,
    errorUpdatedAt,
    isFetching,
    refetch,
  } = useQuery({
    queryKey: mealPlanDetailQueryKey(planId),
    queryFn: ({ signal }) => getMealPlanWeek(planId, signal),
    enabled: isValidId && !isDeleted,
  });

  const isNotFound = !isValidId || (isError && isNotFoundError(error));

  const handleRetry = useRetryFocus(
    isNotFound ? notFoundHeadingRef : headingRef,
    isFetching,
    !isPending && (isNotFound || (!isError && Boolean(plan))),
    refetch,
  );

  useEffect(() => {
    document.title = isNotFound
      ? "Meal plan not found - Meal Planner"
      : plan
        ? `${plan.title} - Meal Planner`
        : "Meal plan - Meal Planner";
  }, [isNotFound, plan]);

  useEffect(() => {
    if (
      !plan ||
      isDeleted ||
      !shouldFocusHeading(location.state) ||
      handledAutoFocusKeyRef.current === location.key
    ) {
      return;
    }
    handledAutoFocusKeyRef.current = location.key;
    const active = document.activeElement;
    const focusIsUnclaimed =
      active === null ||
      active === document.body ||
      active === document.documentElement ||
      active === document.getElementById("main-content");
    if (focusIsUnclaimed) {
      headingRef.current?.focus();
    }
    void navigate(`${location.pathname}${location.search}${location.hash}`, {
      replace: true,
      state: stripFocusHeading(location.state),
    });
  }, [
    plan,
    isDeleted,
    location.key,
    location.pathname,
    location.search,
    location.hash,
    location.state,
    navigate,
  ]);

  function finishDeleteAndLeave(deletedId: string, startedUserId: string | null) {
    const detailKey = mealPlanDetailQueryKey(deletedId);
    if (mountedRef.current) {
      setIsDeleted(true);
      dialog.completeConfirm();
    }
    if (isSameSignedInUser(queryClient, startedUserId)) {
      void queryClient.cancelQueries({ queryKey: detailKey });
      queryClient.removeQueries({ queryKey: detailKey });
      refreshQueryPrefix(queryClient, mealPlansListKeyPrefix);
      refreshQueryPrefix(queryClient, statsQueryKey);
    }
    if (mountedRef.current) {
      void navigate(returnTo, { replace: true });
    }
  }

  const deleteMutation = useMutation({
    mutationFn: ({ deletedId }: { deletedId: string; startedUserId: string | null }) =>
      deleteMealPlan(deletedId),
    onSuccess(_data, { deletedId, startedUserId }) {
      finishDeleteAndLeave(deletedId, startedUserId);
    },
    onError(err, { deletedId, startedUserId }) {
      if (isNotFoundError(err)) {
        finishDeleteAndLeave(deletedId, startedUserId);
        return;
      }
      if (mountedRef.current) dialog.failConfirm(getErrorMessage(err));
    },
  });

  function handleConfirmDelete() {
    if (plan && !deleteMutation.isPending && dialog.beginConfirm()) {
      deleteMutation.mutate({
        deletedId: plan.id,
        startedUserId: getBootstrapUser(queryClient)?.id ?? null,
      });
    }
  }

  if (isNotFound) {
    return <MealPlanNotFoundCard backTo={returnTo} headingRef={notFoundHeadingRef} />;
  }

  if (isPending || isDeleted) {
    return (
      <Card title="Meal plan">
        <p className={styles.loading} role="status" aria-live="polite">
          <span className={styles.spinner} aria-hidden="true" />
          <span>Loading meal plan...</span>
        </p>
      </Card>
    );
  }

  if (isError) {
    return (
      <Card title="Meal plan">
        <ErrorState
          error={error}
          isRetrying={isFetching}
          errorUpdatedAt={errorUpdatedAt}
          onRetry={handleRetry}
          secondaryAction={
            <Link to={returnTo} className={styles.backLink}>
              Back to meal plans
            </Link>
          }
        />
      </Card>
    );
  }

  const dateLabel = formatShortDate(plan.created_at);
  const isDeleting = deleteMutation.isPending;

  return (
    <div className={styles.page}>
      <Card title={plan.title} headingRef={headingRef}>
        <div className={styles.meta}>
          <span>{formatServings(plan.servings)}</span>
          {dateLabel ? <span>Created {dateLabel}</span> : null}
        </div>

        {plan.dietary_preferences.length > 0 ? (
          <ul className={styles.tags} aria-label="Dietary preferences">
            {plan.dietary_preferences.map((diet) => (
              <li key={diet} className={styles.tag}>
                {formatDietLabel(diet)}
              </li>
            ))}
          </ul>
        ) : null}

        <p className={styles.allergyNote} role="note">
          These meals are AI-generated. Always check the ingredients if you have food allergies or
          dietary restrictions. Calories are estimates for one serving of each meal.
        </p>

        <div className={styles.actions}>
          <Button
            type="button"
            variant="quietDanger"
            fullWidth={false}
            buttonRef={dialog.triggerButtonRef}
            disabled={isDeleting}
            onClick={dialog.open}
          >
            Delete plan
          </Button>
          <Link to={returnTo} className={styles.backLink}>
            Back to meal plans
          </Link>
        </div>
      </Card>

      <div className={styles.week}>
        <div className={styles.columnHeaders} aria-hidden="true">
          <span>Day</span>
          <span>Breakfast</span>
          <span>Lunch</span>
          <span>Dinner</span>
        </div>

        {plan.days.map((day) => (
          <section
            key={day.day}
            className={styles.dayRow}
            aria-labelledby={`meal-plan-day-${day.day}`}
          >
            <div>
              <h2 id={`meal-plan-day-${day.day}`} className={styles.dayHeading}>
                Day {day.day}
              </h2>
              {day.calories_per_person ? (
                <p className={styles.dayCalories}>
                  {formatCalories(day.calories_per_person)} per person
                </p>
              ) : null}
            </div>
            <div className={styles.dayMeals}>
              <PlannedMealCard
                planId={plan.id}
                day={day.day}
                slot="breakfast"
                meal={day.breakfast}
              />
              <PlannedMealCard planId={plan.id} day={day.day} slot="lunch" meal={day.lunch} />
              <PlannedMealCard planId={plan.id} day={day.day} slot="dinner" meal={day.dinner} />
            </div>
          </section>
        ))}
      </div>

      <ConfirmDialog
        dialogRef={dialog.dialogRef}
        cancelButtonRef={dialog.cancelButtonRef}
        titleId="delete-meal-plan-dialog-title"
        title="Delete meal plan?"
        message={`Delete "${plan.title}"? Saved recipes linked to this plan will stay in your saved recipes.`}
        confirmLabel="Delete plan"
        loadingLabel="Deleting..."
        isBusy={isDeleting}
        error={dialog.error}
        errorRef={dialog.errorRef}
        onConfirm={handleConfirmDelete}
        onRequestClose={dialog.close}
        onCancel={dialog.handleCancel}
        onClose={dialog.handleClose}
      />
    </div>
  );
}
