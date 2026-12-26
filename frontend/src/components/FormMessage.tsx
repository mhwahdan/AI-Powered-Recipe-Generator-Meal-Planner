import type { ReactNode, Ref } from "react";

import styles from "./FormMessage.module.css";

export interface FormMessageProps {
  variant?: "error" | "info";
  messageRef?: Ref<HTMLDivElement>;
  children: ReactNode;
}

export function FormMessage({ variant = "error", messageRef, children }: FormMessageProps) {
  if (variant === "error") {
    return (
      <div
        ref={messageRef}
        role="alert"
        tabIndex={-1}
        className={`${styles.message} ${styles.error}`}
      >
        {children}
      </div>
    );
  }

  return (
    <div
      ref={messageRef}
      role="status"
      aria-live="polite"
      className={`${styles.message} ${styles.info}`}
    >
      {children}
    </div>
  );
}
