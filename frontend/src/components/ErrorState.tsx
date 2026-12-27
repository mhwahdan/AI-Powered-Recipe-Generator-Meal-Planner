import { type ReactNode, useEffect, useRef } from "react";

import { getErrorMessage } from "../api/errors";
import { Button } from "./Button";
import { FormMessage } from "./FormMessage";
import styles from "./ErrorState.module.css";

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

  useEffect(() => {
    errorRef.current?.focus();
  }, [errorUpdatedAt]);

  function handleRetry() {
    if (isRetrying) {
      return;
    }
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
