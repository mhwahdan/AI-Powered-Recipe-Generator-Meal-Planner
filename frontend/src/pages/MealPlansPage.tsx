import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useNavigate, useSearchParams } from "react-router";

import { useBootstrapQuery } from "../api/bootstrap";
import { refreshQueryPrefix } from "../api/cache";
import {
  type ErrorBody,
  getMealPlanErrorMessage,
  isAbortError,
  isJobInProgressError,
} from "../api/errors";
import {
  type Job,
  type MealPlansView,
  generateMealPlan,
  getMealPlansPage,
  mealPlansListKeyPrefix,
  mealPlansPageQueryKey,
} from "../api/mealPlans";
import { statsQueryKey } from "../api/stats";
import { Card } from "../components/Card";
import { FormMessage } from "../components/FormMessage";
import { MealPlanList } from "../components/MealPlanList";
import { MealPlanProgress } from "../components/MealPlanProgress";
import { RecipeCriteriaForm } from "../components/RecipeCriteriaForm";
import { useFormErrors } from "../hooks/useFormErrors";
import { useListPagination } from "../hooks/useListPagination";
import { useMealPlanJobPolling } from "../hooks/useMealPlanJobPolling";
import {
  DEFAULT_PAGE_SIZE,
  RECIPE_CRITERIA_FIELDS,
  type RecipeCriteriaValues,
  parsePageParam,
} from "../recipes/format";
import styles from "./MealPlansPage.module.css";

function isActiveStatus(job: Job | null | undefined): job is Job {
  return Boolean(job && (job.status === "queued" || job.status === "running"));
}

export function MealPlansPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { data: bootstrap } = useBootstrapQuery();
  const [searchParams] = useSearchParams();
  const page = parsePageParam(searchParams.get("page"));

  const [activeJob, setActiveJob] = useState<Job | null>(null);
  const [lastSubmittedValues, setLastSubmittedValues] = useState<RecipeCriteriaValues | null>(null);
  const [infoNotice, setInfoNotice] = useState<string | null>(null);
  const [progressFocusCount, setProgressFocusCount] = useState(0);

  const mountedRef = useRef(true);
  const finishedJobIdsRef = useRef<Set<string>>(new Set());
  const progressRef = useRef<HTMLDivElement>(null);
  const focusAfterRetryRef = useRef(false);

  const {
    fieldErrors,
    formError,
    fieldRefs,
    formErrorRef,
    beginSubmit,
    finishSubmit,
    setFieldError,
    showFormError,
    handleError,
  } = useFormErrors(RECIPE_CRITERIA_FIELDS);

  useEffect(() => {
    document.title = "Meal plans - Meal Planner";
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (progressFocusCount > 0) {
      progressRef.current?.focus();
    }
  }, [progressFocusCount]);

  const {
    data,
    isPending,
    isError,
    error,
    errorUpdatedAt,
    isFetching,
    isPlaceholderData,
    isFetchedAfterMount,
    refetch,
  } = useQuery({
    queryKey: mealPlansPageQueryKey(page, DEFAULT_PAGE_SIZE),
    queryFn: ({ signal }) => getMealPlansPage(page, DEFAULT_PAGE_SIZE, signal),
    placeholderData: keepPreviousData,
    refetchOnMount: "always",
  });

  const pagination = useListPagination({
    data: data?.plans,
    isFetching,
    isPlaceholderData,
  });

  useEffect(() => {
    if (focusAfterRetryRef.current && !isPending && !isFetching && !isError) {
      focusAfterRetryRef.current = false;
      pagination.headingRef.current?.focus();
    }
  }, [isPending, isFetching, isError, pagination.headingRef]);

  function handleRetryPlans() {
    focusAfterRetryRef.current = true;
    void refetch();
  }

  useEffect(() => {
    if (!data || !isFetchedAfterMount || isPlaceholderData) {
      return;
    }
    const serverJob = data.active_job;
    if (isActiveStatus(serverJob) && !finishedJobIdsRef.current.has(serverJob.id)) {
      setActiveJob((current) => (current?.id === serverJob.id ? current : serverJob));
      setInfoNotice(null);
    }
  }, [data, isFetchedAfterMount, isPlaceholderData]);

  function clearActiveJobInCache(finishedJobId: string): void {
    finishedJobIdsRef.current.add(finishedJobId);
    queryClient.setQueriesData<MealPlansView>({ queryKey: mealPlansListKeyPrefix }, (current) =>
      current && current.active_job?.id === finishedJobId
        ? { ...current, active_job: null }
        : current,
    );
    void queryClient.invalidateQueries({ queryKey: mealPlansListKeyPrefix });
  }

  const displayedActiveJob =
    activeJob ??
    (!isFetchedAfterMount && isActiveStatus(data?.active_job) ? data.active_job : null);

  useMealPlanJobPolling({
    jobId: displayedActiveJob?.id ?? null,
    enabled: Boolean(activeJob) && isFetchedAfterMount && Boolean(bootstrap?.user),
    onUpdated(job) {
      if (!mountedRef.current) {
        return;
      }
      setActiveJob((current) =>
        current && current.id === job.id && current.status !== job.status ? job : current,
      );
    },
    onSucceeded(mealPlanId, jobId) {
      clearActiveJobInCache(jobId);
      refreshQueryPrefix(queryClient, statsQueryKey);
      if (!mountedRef.current) {
        return;
      }
      setActiveJob(null);
      setInfoNotice(null);
      void navigate(`/meal-plans/${mealPlanId}`, { state: { focusHeading: true } });
    },
    onFailed(jobError: ErrorBody | null, jobId: string) {
      clearActiveJobInCache(jobId);
      if (!mountedRef.current) {
        return;
      }
      setActiveJob(null);
      showFormError(getMealPlanErrorMessage(jobError));
    },
    onNotFound(jobId: string) {
      clearActiveJobInCache(jobId);
      if (!mountedRef.current) {
        return;
      }
      setActiveJob(null);
      showFormError(
        "We couldn't find that meal plan job anymore. Check your saved plans below or try generating again.",
      );
    },
  });

  const startMutation = useMutation({
    mutationFn: generateMealPlan,
    onSuccess(job) {
      finishSubmit();
      queryClient.setQueriesData<MealPlansView>({ queryKey: mealPlansListKeyPrefix }, (current) =>
        current ? { ...current, active_job: job } : current,
      );
      if (!mountedRef.current) {
        return;
      }
      setInfoNotice(null);
      setActiveJob(job);
      setProgressFocusCount((count) => count + 1);
    },
    async onError(err) {
      finishSubmit();
      if (!mountedRef.current || isAbortError(err)) {
        return;
      }
      if (isJobInProgressError(err)) {
        const refreshed = await refetch();
        if (!mountedRef.current) {
          return;
        }
        const serverJob = refreshed.data?.active_job;
        if (isActiveStatus(serverJob)) {
          finishedJobIdsRef.current.delete(serverJob.id);
          setActiveJob(serverJob);
          setInfoNotice(null);
          setProgressFocusCount((count) => count + 1);
        } else {
          setInfoNotice(
            "Your previous meal plan just finished generating. Check the saved plans below or start a new one.",
          );
        }
        return;
      }
      handleError(err, RECIPE_CRITERIA_FIELDS, getMealPlanErrorMessage(err));
    },
  });

  function handleGenerate(values: RecipeCriteriaValues): boolean {
    if (!beginSubmit(startMutation.isPending)) {
      return false;
    }
    setInfoNotice(null);
    setLastSubmittedValues(values);
    startMutation.mutate(values);
    return true;
  }

  const fromState = {
    from: page > 1 ? `/meal-plans?page=${page}` : "/meal-plans",
  };

  return (
    <div className={styles.page}>
      <Card title="Meal plans">
        {isPending ? (
          <p className={styles.loading} role="status" aria-live="polite">
            <span className={styles.spinner} aria-hidden="true" />
            <span>Loading meal plans...</span>
          </p>
        ) : displayedActiveJob ? (
          <MealPlanProgress job={displayedActiveJob} progressRef={progressRef} />
        ) : (
          <>
            <p className={styles.intro}>
              Add ingredients or pick dietary preferences to generate a 7-day plan with breakfast,
              lunch, and dinner.
            </p>

            {infoNotice ? <FormMessage variant="info">{infoNotice}</FormMessage> : null}

            <RecipeCriteriaForm
              submitLabel="Generate meal plan"
              loadingLabel="Starting..."
              isSubmitting={startMutation.isPending}
              initialValues={lastSubmittedValues ?? undefined}
              formError={formError}
              fieldErrors={fieldErrors}
              fieldRefs={fieldRefs}
              formErrorRef={formErrorRef}
              onFieldError={setFieldError}
              onSubmit={handleGenerate}
            />
          </>
        )}
      </Card>

      <MealPlanList
        plans={data?.plans}
        isPending={isPending}
        isError={isError}
        error={error}
        errorUpdatedAt={errorUpdatedAt}
        isFetching={isFetching}
        isPastEnd={pagination.isPastEnd}
        isPageLoading={pagination.isPageLoading}
        page={pagination.page}
        displayedPage={pagination.displayedPage}
        totalPages={pagination.totalPages}
        headingRef={pagination.headingRef}
        fromState={fromState}
        onRetry={handleRetryPlans}
        onPageChange={pagination.goToPage}
      />
    </div>
  );
}
