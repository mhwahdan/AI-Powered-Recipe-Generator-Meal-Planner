import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";

import { getBootstrapUser } from "../api/bootstrap";
import { type ErrorBody, isAbortError, isNotFoundError } from "../api/errors";
import { type Job, getJob } from "../api/mealPlans";
import { handleNotAuthenticatedError } from "../api/queryClient";

export const JOB_POLL_INTERVAL_MS = 2000;

export interface UseMealPlanJobPollingOptions {
  jobId: string | null;
  enabled: boolean;
  onUpdated?: (job: Job) => void;
  onSucceeded: (mealPlanId: string, jobId: string) => void;
  onFailed: (error: ErrorBody | null, jobId: string) => void;
  onNotFound: (jobId: string) => void;
}

export function useMealPlanJobPolling({
  jobId,
  enabled,
  onUpdated,
  onSucceeded,
  onFailed,
  onNotFound,
}: UseMealPlanJobPollingOptions): void {
  const queryClient = useQueryClient();

  const onUpdatedRef = useRef(onUpdated);
  const onSucceededRef = useRef(onSucceeded);
  const onFailedRef = useRef(onFailed);
  const onNotFoundRef = useRef(onNotFound);

  useEffect(() => {
    onUpdatedRef.current = onUpdated;
    onSucceededRef.current = onSucceeded;
    onFailedRef.current = onFailed;
    onNotFoundRef.current = onNotFound;
  });

  useEffect(() => {
    if (!enabled || !jobId) {
      return;
    }

    let cancelled = false;
    let timerId: ReturnType<typeof setTimeout> | null = null;
    let activeController: AbortController | null = null;

    function scheduleNext(): void {
      if (cancelled) {
        return;
      }
      timerId = setTimeout(() => {
        void pollOnce();
      }, JOB_POLL_INTERVAL_MS);
    }

    async function pollOnce(): Promise<void> {
      if (cancelled || !jobId) {
        return;
      }
      if (getBootstrapUser(queryClient) === null) {
        cancelled = true;
        return;
      }

      const controller = new AbortController();
      activeController = controller;

      try {
        const job = await getJob(jobId, controller.signal);
        if (cancelled) {
          return;
        }
        if (job.status === "succeeded") {
          cancelled = true;
          if (job.meal_plan_id) {
            onSucceededRef.current(job.meal_plan_id, jobId);
          } else {
            onFailedRef.current(null, jobId);
          }
          return;
        }
        if (job.status === "failed") {
          cancelled = true;
          onFailedRef.current(job.error, jobId);
          return;
        }
        onUpdatedRef.current?.(job);
        scheduleNext();
      } catch (error) {
        if (cancelled || isAbortError(error)) {
          return;
        }
        if (handleNotAuthenticatedError(queryClient, error)) {
          cancelled = true;
          return;
        }
        if (isNotFoundError(error)) {
          cancelled = true;
          onNotFoundRef.current(jobId);
          return;
        }
        // Keep progress visible on transient poll errors and try again.
        scheduleNext();
      } finally {
        if (activeController === controller) {
          activeController = null;
        }
      }
    }

    scheduleNext();

    return () => {
      cancelled = true;
      if (timerId !== null) {
        clearTimeout(timerId);
        timerId = null;
      }
      activeController?.abort();
      activeController = null;
    };
  }, [jobId, enabled, queryClient]);
}
