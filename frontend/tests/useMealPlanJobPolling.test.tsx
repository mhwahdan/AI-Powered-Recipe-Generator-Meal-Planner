import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { type Job, getJob } from "../src/api/mealPlans";
import { JOB_POLL_INTERVAL_MS, useMealPlanJobPolling } from "../src/hooks/useMealPlanJobPolling";
import { apiError, createSignedInClient, createWrapper } from "./helpers";

vi.mock("../src/api/mealPlans", () => ({ getJob: vi.fn() }));

const getJobMock = vi.mocked(getJob);

function job(values: Partial<Job>): Job {
  return { id: "job-1", status: "running", meal_plan_id: null, error: null, ...values } as Job;
}

function startPolling(client = createSignedInClient()) {
  const callbacks = {
    onUpdated: vi.fn(),
    onSucceeded: vi.fn(),
    onFailed: vi.fn(),
    onNotFound: vi.fn(),
  };
  const view = renderHook(
    () => useMealPlanJobPolling({ jobId: "job-1", enabled: true, ...callbacks }),
    { wrapper: createWrapper(client) },
  );
  return { ...callbacks, ...view };
}

async function waitForPolls(count: number) {
  await act(() => vi.advanceTimersByTimeAsync(count * JOB_POLL_INTERVAL_MS));
}

beforeEach(() => {
  vi.useFakeTimers();
  getJobMock.mockReset();
});

afterEach(() => {
  vi.useRealTimers();
});

describe("useMealPlanJobPolling", () => {
  it("asks again until the plan is ready, then stops", async () => {
    getJobMock
      .mockResolvedValueOnce(job({ status: "queued" }))
      .mockResolvedValueOnce(job({ status: "running" }))
      .mockResolvedValue(job({ status: "succeeded", meal_plan_id: "plan-1" }));
    const { onUpdated, onSucceeded, onFailed } = startPolling();

    await waitForPolls(5);

    expect(getJobMock).toHaveBeenCalledTimes(3);
    expect(onUpdated).toHaveBeenCalledTimes(2);
    expect(onSucceeded).toHaveBeenCalledExactlyOnceWith("plan-1", "job-1");
    expect(onFailed).not.toHaveBeenCalled();
  });

  it("reports a failed job and stops", async () => {
    const error = { code: "ai_timeout", message: "Too slow.", fields: [] };
    getJobMock.mockResolvedValue(job({ status: "failed", error }));
    const { onFailed } = startPolling();

    await waitForPolls(3);

    expect(onFailed).toHaveBeenCalledExactlyOnceWith(error, "job-1");
    expect(getJobMock).toHaveBeenCalledTimes(1);
  });

  it("treats a finished job without a plan as failed", async () => {
    getJobMock.mockResolvedValue(job({ status: "succeeded" }));
    const { onFailed, onSucceeded } = startPolling();

    await waitForPolls(1);

    expect(onFailed).toHaveBeenCalledExactlyOnceWith(null, "job-1");
    expect(onSucceeded).not.toHaveBeenCalled();
  });

  it("keeps going after a connection problem", async () => {
    getJobMock
      .mockRejectedValueOnce(apiError(0, "network_error"))
      .mockResolvedValue(job({ status: "succeeded", meal_plan_id: "plan-1" }));
    const { onSucceeded, onFailed } = startPolling();

    await waitForPolls(2);

    expect(onFailed).not.toHaveBeenCalled();
    expect(onSucceeded).toHaveBeenCalledTimes(1);
  });

  it("stops when the job no longer exists", async () => {
    getJobMock.mockRejectedValue(apiError(404, "not_found"));
    const { onNotFound } = startPolling();

    await waitForPolls(3);

    expect(onNotFound).toHaveBeenCalledExactlyOnceWith("job-1");
    expect(getJobMock).toHaveBeenCalledTimes(1);
  });

  it("stops when the session has expired", async () => {
    getJobMock.mockRejectedValue(apiError(401, "not_authenticated"));
    const { onFailed } = startPolling();

    await waitForPolls(3);

    expect(getJobMock).toHaveBeenCalledTimes(1);
    expect(onFailed).not.toHaveBeenCalled();
  });

  it("asks nothing when no one is signed in", async () => {
    startPolling(createSignedInClient(null));
    await waitForPolls(2);
    expect(getJobMock).not.toHaveBeenCalled();
  });

  it("cancels its request when the user leaves the page", async () => {
    let finish: (value: Job) => void = () => {};
    getJobMock.mockReturnValue(
      new Promise((resolve) => {
        finish = resolve;
      }),
    );
    const { unmount, onSucceeded } = startPolling();
    await waitForPolls(1);
    const signal = getJobMock.mock.calls[0]?.[1];

    unmount();
    finish(job({ status: "succeeded", meal_plan_id: "plan-1" }));
    await waitForPolls(2);

    expect(signal?.aborted).toBe(true);
    expect(onSucceeded).not.toHaveBeenCalled();
    expect(getJobMock).toHaveBeenCalledTimes(1);
  });
});
