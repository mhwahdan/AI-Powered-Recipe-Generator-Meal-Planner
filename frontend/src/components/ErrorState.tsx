import { type ReactNode, useEffect, useRef } from "react";

import { getErrorMessage } from "../api/errors";
import { Button } from "./Button";
import { FormMessage } from "./FormMessage";
import styles from "./ErrorState.module.css";

function isUnclaimedFocus(active: Element | null, errorEl: HTMLElement | null): boolean {
  return (
    active === null ||
    !active.isConnected ||
    active === document.body ||
    active === document.documentElement ||
    active === errorEl ||
    active.id === "main-content" ||
    active.matches("h1[tabindex='-1'], h2[tabindex='-1']")
  );
}

export interface ErrorStateProps {
  error: unknown;
  isRetrying: boolean;
  errorUpdatedAt: number;
  onRetry: () => void;
  fullWidth?: boolean;
  secondaryAction?: ReactNode;
}

export function ErrorState({
  error,
  isRetrying,
  errorUpdatedAt,
  onRetry,
  fullWidth = false,
  secondaryAction,
}: ErrorStateProps) {
  const errorRef = useRef<HTMLDivElement>(null);
  const tryAgainButtonRef = useRef<HTMLButtonElement>(null);
  const retryTriggeredRef = useRef(false);

  useEffect(() => {
    const wasRetry = retryTriggeredRef.current;
    retryTriggeredRef.current = false;
    const active = document.activeElement;
    if (
      (wasRetry && active === tryAgainButtonRef.current) ||
      isUnclaimedFocus(active, errorRef.current)
    ) {
      errorRef.current?.focus();
    }
  }, [errorUpdatedAt]);

  function handleRetry() {
    if (isRetrying) {
      return;
    }
    retryTriggeredRef.current = true;
    onRetry();
  }

  return (
    <div className={styles.errorState}>
      <FormMessage variant="error" messageRef={errorRef}>
        {getErrorMessage(error)}
      </FormMessage>
      <div className={styles.actions}>
        <Button
          type="button"
          variant="primary"
          fullWidth={fullWidth}
          buttonRef={tryAgainButtonRef}
          ariaDisabled={isRetrying}
          loading={isRetrying}
          loadingLabel="Retrying..."
          onClick={handleRetry}
        >
          Try again
        </Button>
        {secondaryAction}
      </div>
    </div>
  );
}
