import { useQuery } from "@tanstack/react-query";
import { useEffect } from "react";
import { Link } from "react-router";

import { getErrorMessage } from "../api/errors";
import { getStats, statsQueryKey } from "../api/stats";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { FormMessage } from "../components/FormMessage";
import { StarRatingDisplay } from "../components/StarRatingDisplay";
import { StatsBarList } from "../components/StatsBarList";
import { formatAverageRating, formatDietName } from "../recipes/format";
import styles from "./StatsPage.module.css";

export function StatsPage() {
  useEffect(() => {
    document.title = "Stats - Meal Planner";
  }, []);

  const {
    data: stats,
    isPending,
    isError,
    error,
    isFetching,
    refetch,
  } = useQuery({
    queryKey: statsQueryKey,
    queryFn: ({ signal }) => getStats(signal),
  });

  if (isPending) {
    return (
      <Card title="Stats">
        <p className={styles.loading} role="status" aria-live="polite">
          <span className={styles.spinner} aria-hidden="true" />
          <span>Loading stats...</span>
        </p>
      </Card>
    );
  }

  if (isError) {
    return (
      <Card title="Stats">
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
      </Card>
    );
  }

  const isEmpty = stats.total_recipes === 0 && stats.total_meal_plans === 0;

  return (
    <Card title="Stats">
      <div className={styles.content}>
        <dl className={styles.summaryGrid}>
          <div className={styles.summaryItem}>
            <dt className={styles.summaryLabel}>Saved recipes</dt>
            <dd className={styles.summaryValue}>{stats.total_recipes}</dd>
          </div>
          <div className={styles.summaryItem}>
            <dt className={styles.summaryLabel}>Meal plans</dt>
            <dd className={styles.summaryValue}>{stats.total_meal_plans}</dd>
          </div>
          <div className={styles.summaryItem}>
            <dt className={styles.summaryLabel}>Saved in last 7 days</dt>
            <dd className={styles.summaryValue}>{stats.recipes_last_7_days}</dd>
          </div>
          <div className={styles.summaryItem}>
            <dt className={styles.summaryLabel}>Average rating</dt>
            <dd className={styles.summaryValue}>{formatAverageRating(stats.average_rating)}</dd>
          </div>
        </dl>

        {isEmpty ? (
          <div className={styles.emptyState}>
            <p>You haven&apos;t saved any recipes or meal plans yet.</p>
            <p>
              <Link to="/">Generate recipes</Link>
            </p>
          </div>
        ) : (
          <>
            <section className={styles.section} aria-labelledby="stats-ingredients-heading">
              <h2 id="stats-ingredients-heading" className={styles.sectionHeading}>
                Top ingredients
              </h2>
              <StatsBarList
                items={stats.top_ingredients.map((item) => ({
                  label: item.name,
                  count: item.count,
                }))}
                emptyMessage="No ingredients recorded yet."
              />
            </section>

            <section className={styles.section} aria-labelledby="stats-diets-heading">
              <h2 id="stats-diets-heading" className={styles.sectionHeading}>
                Recipes by diet
              </h2>
              <StatsBarList
                items={stats.by_diet.map((item) => ({
                  label: formatDietName(item.name),
                  count: item.count,
                }))}
                emptyMessage="No dietary tags used yet."
              />
            </section>

            <section className={styles.section} aria-labelledby="stats-highest-rated-heading">
              <h2 id="stats-highest-rated-heading" className={styles.sectionHeading}>
                Highest-rated recipes
              </h2>
              {stats.highest_rated.length === 0 ? (
                <p>No rated recipes yet.</p>
              ) : (
                <ol className={styles.ratedList}>
                  {stats.highest_rated.map((item) => (
                    <li key={item.id} className={styles.ratedItem}>
                      <Link to={`/recipes/${item.id}`} className={styles.ratedLink}>
                        <span className={styles.ratedTitle}>{item.title}</span>
                        <StarRatingDisplay stars={item.stars} />
                      </Link>
                    </li>
                  ))}
                </ol>
              )}
            </section>
          </>
        )}
      </div>
    </Card>
  );
}
