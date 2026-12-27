import type { ReactNode, Ref, RefObject, SyntheticEvent } from "react";

import { Button } from "./Button";
import { FormMessage } from "./FormMessage";
import styles from "./ConfirmDialog.module.css";

export interface ConfirmDialogProps {
  dialogRef: RefObject<HTMLDialogElement | null>;
  cancelButtonRef: RefObject<HTMLButtonElement | null>;
  titleId: string;
  title: string;
  message: string;
  confirmLabel: string;
  loadingLabel: string;
  isBusy: boolean;
  error: ReactNode | null;
  errorRef?: Ref<HTMLDivElement>;
  onConfirm: () => void;
  onRequestClose: () => void;
  onCancel: (event: SyntheticEvent<HTMLDialogElement>) => void;
  onClose: () => void;
}

export function ConfirmDialog({
  dialogRef,
  cancelButtonRef,
  titleId,
  title,
  message,
  confirmLabel,
  loadingLabel,
  isBusy,
  error,
  errorRef,
  onConfirm,
  onRequestClose,
  onCancel,
  onClose,
}: ConfirmDialogProps) {
  return (
    <dialog
      ref={dialogRef}
      aria-labelledby={titleId}
      className={styles.dialog}
      onCancel={onCancel}
      onClose={onClose}
    >
      <div className={styles.dialogBody}>
        <h2 id={titleId} className={styles.dialogTitle}>
          {title}
        </h2>
        <p className={styles.dialogText}>{message}</p>

        {error ? (
          <FormMessage variant="error" messageRef={errorRef}>
            {error}
          </FormMessage>
        ) : null}

        <div className={styles.dialogActions}>
          <Button
            type="button"
            variant="secondary"
            fullWidth={false}
            buttonRef={cancelButtonRef}
            disabled={isBusy}
            onClick={onRequestClose}
          >
            Cancel
          </Button>
          <Button
            type="button"
            variant="danger"
            fullWidth={false}
            disabled={isBusy}
            loading={isBusy}
            loadingLabel={loadingLabel}
            onClick={onConfirm}
          >
            {confirmLabel}
          </Button>
        </div>
      </div>
    </dialog>
  );
}
