import { type ReactNode, type SyntheticEvent, useEffect, useRef, useState } from "react";

export function useConfirmDialog() {
  const [error, setError] = useState<ReactNode | null>(null);
  const [errorFocusCount, setErrorFocusCount] = useState(0);

  const dialogRef = useRef<HTMLDialogElement>(null);
  const cancelButtonRef = useRef<HTMLButtonElement>(null);
  const triggerButtonRef = useRef<HTMLButtonElement>(null);
  const errorRef = useRef<HTMLDivElement>(null);
  const busyRef = useRef(false);
  const completedRef = useRef(false);

  useEffect(() => {
    if (errorFocusCount > 0) {
      errorRef.current?.focus();
    }
  }, [errorFocusCount]);

  function open(): void {
    completedRef.current = false;
    setError(null);
    dialogRef.current?.showModal();
    cancelButtonRef.current?.focus();
  }

  function close(): void {
    if (busyRef.current) {
      return;
    }
    dialogRef.current?.close();
  }

  function handleCancel(event: SyntheticEvent<HTMLDialogElement>): void {
    if (busyRef.current) {
      event.preventDefault();
    }
  }

  function handleClose(): void {
    setError(null);
    if (!completedRef.current) {
      triggerButtonRef.current?.focus();
    }
  }

  function beginConfirm(): boolean {
    if (busyRef.current) {
      return false;
    }
    busyRef.current = true;
    setError(null);
    return true;
  }

  function failConfirm(message: ReactNode): void {
    busyRef.current = false;
    setError(message);
    setErrorFocusCount((count) => count + 1);
  }

  function completeConfirm(): void {
    busyRef.current = false;
    completedRef.current = true;
    dialogRef.current?.close();
  }

  return {
    dialogRef,
    cancelButtonRef,
    triggerButtonRef,
    errorRef,
    error,
    open,
    close,
    handleCancel,
    handleClose,
    beginConfirm,
    failConfirm,
    completeConfirm,
  };
}
