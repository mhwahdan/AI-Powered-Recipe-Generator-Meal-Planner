import { type RefObject, useEffect, useRef } from "react";

/** Focuses a heading once a user-triggered retry finishes cleanly, unless focus moved elsewhere. */
export function useRetryFocus(
  headingRef: RefObject<HTMLElement | null>,
  isFetching: boolean,
  isReady: boolean,
  onRetry: () => unknown,
): () => void {
  const pendingRef = useRef(false);

  useEffect(() => {
    if (!pendingRef.current || isFetching) {
      return;
    }
    pendingRef.current = false;
    if (!isReady) {
      return;
    }
    const active = document.activeElement;
    if (
      active === null ||
      !active.isConnected ||
      active === document.body ||
      active === document.documentElement
    ) {
      headingRef.current?.focus();
    }
  }, [headingRef, isFetching, isReady]);

  return function handleRetry() {
    pendingRef.current = true;
    void onRetry();
  };
}
