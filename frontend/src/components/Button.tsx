import type { MouseEventHandler, ReactNode, Ref } from "react";

import styles from "./Button.module.css";

export interface ButtonProps {
  type?: "button" | "submit" | "reset";
  variant?: "primary" | "secondary" | "danger";
  fullWidth?: boolean;
  disabled?: boolean;
  ariaDisabled?: boolean;
  loading?: boolean;
  loadingLabel?: string;
  buttonRef?: Ref<HTMLButtonElement>;
  ariaLabel?: string;
  onClick?: MouseEventHandler<HTMLButtonElement>;
  children: ReactNode;
}

export function Button({
  type = "button",
  variant = "primary",
  fullWidth = true,
  disabled = false,
  ariaDisabled = false,
  loading = false,
  loadingLabel,
  buttonRef,
  ariaLabel,
  onClick,
  children,
}: ButtonProps) {
  const variantClass =
    variant === "secondary"
      ? styles.secondary
      : variant === "danger"
        ? styles.danger
        : styles.primary;
  const widthClass = fullWidth ? styles.fullWidth : styles.autoWidth;
  const isNativeDisabled = disabled || (loading && !ariaDisabled);

  return (
    <button
      ref={buttonRef}
      type={type}
      className={`${styles.button} ${variantClass} ${widthClass}`}
      disabled={isNativeDisabled}
      aria-disabled={ariaDisabled && !isNativeDisabled ? true : undefined}
      aria-busy={loading ? true : undefined}
      aria-label={ariaLabel}
      onClick={onClick}
    >
      {loading ? <span className={styles.spinner} aria-hidden="true" /> : null}
      <span>{loading && loadingLabel ? loadingLabel : children}</span>
    </button>
  );
}
