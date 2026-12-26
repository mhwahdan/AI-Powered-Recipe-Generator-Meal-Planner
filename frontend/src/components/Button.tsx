import type { MouseEventHandler, ReactNode } from "react";

import styles from "./Button.module.css";

export interface ButtonProps {
  type?: "button" | "submit" | "reset";
  variant?: "primary" | "secondary";
  disabled?: boolean;
  loading?: boolean;
  loadingLabel?: string;
  onClick?: MouseEventHandler<HTMLButtonElement>;
  children: ReactNode;
}

export function Button({
  type = "button",
  variant = "primary",
  disabled = false,
  loading = false,
  loadingLabel,
  onClick,
  children,
}: ButtonProps) {
  const variantClass = variant === "secondary" ? styles.secondary : styles.primary;
  const isDisabled = disabled || loading;

  return (
    <button
      type={type}
      className={`${styles.button} ${variantClass}`}
      disabled={isDisabled}
      aria-busy={loading ? true : undefined}
      onClick={onClick}
    >
      {loading ? <span className={styles.spinner} aria-hidden="true" /> : null}
      <span>{loading && loadingLabel ? loadingLabel : children}</span>
    </button>
  );
}
