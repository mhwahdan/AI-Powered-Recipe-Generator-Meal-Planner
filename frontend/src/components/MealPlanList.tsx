import type { Ref } from "react";
import { Link } from "react-router";

import { getErrorMessage } from "../api/errors";
import type { MealPlanPage } from "../api/mealPlans";
import { formatDietLabel, formatServings, formatShortDate } from "../recipes/format";
import { Button } from "./Button";
import { FormMessage } from "./FormMessage";
import { PaginationNav } from "./PaginationNav";
import styles from "./MealPlanList.module.css";

export interface MealPlanListProps {
  plans: MealPlanPage | undefined;
  isPending: boolean;
  isError: boolean;
  error: unknown;
  isFetching: boolean;
  isPastEnd: boolean;
  isPageLoading: boolean;
  page: number;
  displayedPage: number;
  totalPages: number;
  headingRef: Ref<HTMLHeadingElement>;
  fromState: { from: string };
  onRetry: () => void;
  onPageChange: (nextPage: number) => void;
}

export function MealPlanList({
  plans,
  isPending,
  isError,
  error,
  isFetching,
  isPastEnd,
  isPageLoading,
  page,
  displayedPage,
  totalPages,
  headingRef,
  fromState,
  onRetry,
  onPageChange,
}: MealPlanListProps) {
  return (
    <section className={styles.card} aria-labelledby="saved-meal-plans-heading">
      <h2 id="saved-meal-plans-heading" ref={headingRef} className={styles.heading} tabIndex={-1}>
        Saved meal plans
      </h2>

      {isPending || isPastEnd ? (
        <p className={styles.loading} role="status" aria-live="polite">
          <span className={styles.spinner} aria-hidden="true" />
          <span>Loading saved meal plans...</span>
        </p>
      ) : isError && !plans ? (
        <div className={styles.errorState}>
          <FormMessage variant="error">{getErrorMessage(error)}</FormMessage>
          <div>
            <Button
              type="button"
              variant="primary"
              fullWidth={false}
              loading={isFetching}
              loadingLabel="Retrying..."
              onClick={onRetry}
            >
              Try again
            </Button>
          </div>
        </div>
      ) : !plans || plans.total === 0 ? (
        <p className={styles.emptyText}>
          You don&apos;t have any saved meal plans yet. Generate your first weekly plan above.
        </p>
      ) : (
        <div
          className={isPageLoading ? `${styles.content} ${styles.contentBusy}` : styles.content}
          aria-busy={isPageLoading ? true : undefined}
        >
          {isError ? <FormMessage variant="error">{getErrorMessage(error)}</FormMessage> : null}

          <p
            className={isPageLoading ? styles.loading : styles.srOnly}
            role="status"
            aria-live="polite"
          >
            {isPageLoading ? (
              <>
                <span className={styles.spinner} aria-hidden="true" />
                <span>Loading page {page}...</span>
              </>
            ) : (
              `Showing page ${displayedPage} of ${totalPages}.`
            )}
          </p>

          <ul className={styles.list}>
            {plans.items.map((plan) => {
              const dateLabel = formatShortDate(plan.created_at);
              return (
                <li key={plan.id} className={styles.item}>
                  <Link to={`/meal-plans/${plan.id}`} state={fromState} className={styles.itemLink}>
                    <h3 className={styles.itemTitle}>{plan.title}</h3>
                    <div className={styles.itemMeta}>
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
                  </Link>
                </li>
              );
            })}
          </ul>

          <PaginationNav
            ariaLabel="Meal plans pagination"
            page={displayedPage}
            totalPages={totalPages}
            isLoading={isPageLoading}
            onPageChange={onPageChange}
          />
        </div>
      )}
    </section>
  );
}
