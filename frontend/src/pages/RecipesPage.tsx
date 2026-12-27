import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { Link, useLocation, useSearchParams } from "react-router";

import { getErrorMessage } from "../api/errors";
import { listRecipes, recipesListQueryKey } from "../api/recipes";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { FormMessage } from "../components/FormMessage";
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
  const [searchParams, setSearchParams] = useSearchParams();
  const page = parsePageParam(searchParams.get("page"));

  const headingRef = useRef<HTMLHeadingElement>(null);
  const lastLoadedPageRef = useRef<number | null>(null);
  const pendingPageRef = useRef<number | null>(null);

  useEffect(() => {
    document.title = "Saved recipes - Meal Planner";
  }, []);

  const { data, isPending, isError, error, isFetching, isPlaceholderData, refetch } = useQuery({
    queryKey: recipesListQueryKey(page, DEFAULT_PAGE_SIZE),
    queryFn: ({ signal }) => listRecipes(page, DEFAULT_PAGE_SIZE, signal),
    placeholderData: keepPreviousData,
  });

  const isPastEnd = Boolean(!isPlaceholderData && data && data.items.length === 0 && page > 1);
  const isPageLoading = isFetching && isPlaceholderData;

  useEffect(() => {
    if (!isPlaceholderData && (!isFetching || data?.page === page)) {
      pendingPageRef.current = null;
    }
  }, [isPlaceholderData, isFetching, data?.page, page]);

  useEffect(() => {
    if (!data || isPlaceholderData || isPastEnd) {
      return;
    }
    if (lastLoadedPageRef.current !== null && lastLoadedPageRef.current !== data.page) {
      headingRef.current?.focus();
    }
    lastLoadedPageRef.current = data.page;
  }, [data, isPlaceholderData, isPastEnd]);

  useEffect(() => {
    if (!data || isPlaceholderData || data.items.length > 0 || page <= 1) {
      return;
    }
    if (data.total > 0) {
      const lastPage = Math.max(1, Math.ceil(data.total / data.page_size));
      if (lastPage !== page) {
        setSearchParams(lastPage === 1 ? {} : { page: String(lastPage) }, { replace: true });
      }
    } else {
      setSearchParams({}, { replace: true });
    }
  }, [data, isPlaceholderData, page, setSearchParams]);

  const displayedPage = data ? data.page : page;
  const totalPages = data ? Math.max(1, Math.ceil(data.total / data.page_size)) : 1;

  function goToPage(targetPage: number) {
    if (isPageLoading || pendingPageRef.current !== null) {
      return;
    }
    const clampedPage = Math.min(totalPages, Math.max(1, targetPage));
    if (clampedPage === displayedPage || clampedPage === page) {
      return;
    }
    pendingPageRef.current = clampedPage;
    if (clampedPage <= 1) {
      setSearchParams({});
    } else {
      setSearchParams({ page: String(clampedPage) });
    }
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
        <div className={styles.errorState}>
          <FormMessage variant="error">{getErrorMessage(error)}</FormMessage>
          <div>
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
          </div>
        </div>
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
            {data.items.map((recipe) => {
              const duration = formatDuration(recipe.total_minutes);
              return (
                <li key={recipe.id} className={styles.item}>
                  <Link to={`/recipes/${recipe.id}`} state={fromState} className={styles.itemLink}>
                    <h2 className={styles.itemTitle}>{recipe.title}</h2>
                    <div className={styles.itemMeta}>
                      {duration ? <span>{duration}</span> : null}
                      <span>{formatServings(recipe.servings)}</span>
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

          <nav aria-label="Pagination" className={styles.pagination}>
            <Button
              type="button"
              variant="secondary"
              fullWidth={false}
              disabled={displayedPage <= 1}
              ariaDisabled={isPageLoading}
              onClick={() => goToPage(displayedPage - 1)}
            >
              Previous
            </Button>
            <span className={styles.pageInfo}>
              Page {displayedPage} of {totalPages}
            </span>
            <Button
              type="button"
              variant="secondary"
              fullWidth={false}
              disabled={displayedPage >= totalPages}
              ariaDisabled={isPageLoading}
              onClick={() => goToPage(displayedPage + 1)}
            >
              Next
            </Button>
          </nav>
        </div>
      )}
    </Card>
  );
}
