import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { Link, useLocation, useSearchParams } from "react-router";

import { listRecipes, recipesListQueryKey } from "../api/recipes";
import { Card } from "../components/Card";
import { ErrorState } from "../components/ErrorState";
import { PaginationNav } from "../components/PaginationNav";
import { StarRatingDisplay } from "../components/StarRatingDisplay";
import { useListPagination } from "../hooks/useListPagination";
import {
  DEFAULT_PAGE_SIZE,
  formatDietLabel,
  formatDuration,
  formatServings,
  parsePageParam,
} from "../recipes/format";
import styles from "./RecipesPage.module.css";

export function RecipesPage() {
  const location = useLocation();
  const [searchParams] = useSearchParams();
  const page = parsePageParam(searchParams.get("page"));

  useEffect(() => {
    document.title = "Saved recipes - Meal Planner";
  }, []);

  const {
    data,
    isPending,
    isError,
    error,
    errorUpdatedAt,
    isFetching,
    isPlaceholderData,
    refetch,
  } = useQuery({
    queryKey: recipesListQueryKey(page, DEFAULT_PAGE_SIZE),
    queryFn: ({ signal }) => listRecipes(page, DEFAULT_PAGE_SIZE, signal),
    placeholderData: keepPreviousData,
  });

  const { displayedPage, totalPages, isPastEnd, isPageLoading, headingRef, goToPage } =
    useListPagination({
      data,
      isFetching,
      isPlaceholderData,
    });

  const focusAfterRetryRef = useRef(false);

  useEffect(() => {
    if (focusAfterRetryRef.current && !isPending && !isFetching && !isError) {
      focusAfterRetryRef.current = false;
      headingRef.current?.focus();
    }
  }, [isPending, isFetching, isError, headingRef]);

  function handleRetry() {
    focusAfterRetryRef.current = true;
    void refetch();
  }

  const fromState = { from: `${location.pathname}${location.search}` };

  return (
    <Card title="Saved recipes" headingRef={headingRef}>
      {isPending || isPastEnd ? (
        <p className={styles.loading} role="status" aria-live="polite">
          <span className={styles.spinner} aria-hidden="true" />
          <span>Loading saved recipes...</span>
        </p>
      ) : isError && !data ? (
        <ErrorState
          error={error}
          isRetrying={isFetching}
          errorUpdatedAt={errorUpdatedAt}
          onRetry={handleRetry}
        />
      ) : data.total === 0 ? (
        <div className={styles.emptyState}>
          <p>You don&apos;t have any saved recipes yet.</p>
          <p>
            <Link to="/">Generate recipes</Link>
          </p>
        </div>
      ) : (
        <div
          className={isPageLoading ? `${styles.content} ${styles.contentBusy}` : styles.content}
          aria-busy={isPageLoading ? true : undefined}
        >
          {isError ? (
            <ErrorState
              error={error}
              isRetrying={isFetching}
              errorUpdatedAt={errorUpdatedAt}
              onRetry={handleRetry}
            />
          ) : null}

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
            {data.items.map((recipe) => {
              const duration = formatDuration(recipe.total_minutes);
              return (
                <li key={recipe.id} className={styles.item}>
                  <Link to={`/recipes/${recipe.id}`} state={fromState} className={styles.itemLink}>
                    <h2 className={styles.itemTitle}>{recipe.title}</h2>
                    <div className={styles.itemMeta}>
                      {duration ? <span>{duration}</span> : null}
                      <span>{formatServings(recipe.servings)}</span>
                      {recipe.rating ? <StarRatingDisplay stars={recipe.rating.stars} /> : null}
                    </div>
                    {recipe.dietary_tags.length > 0 ? (
                      <ul className={styles.tags} aria-label="Dietary tags">
                        {recipe.dietary_tags.map((tag) => (
                          <li key={tag} className={styles.tag}>
                            {formatDietLabel(tag)}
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
            ariaLabel="Saved recipes pagination"
            page={displayedPage}
            totalPages={totalPages}
            isLoading={isPageLoading}
            onPageChange={goToPage}
          />
        </div>
      )}
    </Card>
  );
}
