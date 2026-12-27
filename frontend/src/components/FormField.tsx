import type { ChangeEvent, InputHTMLAttributes, KeyboardEvent, Ref } from "react";

import styles from "./FormField.module.css";

export interface FormFieldProps {
  id: string;
  name: string;
  label: string;
  type: "email" | "password" | "text" | "number";
  autoComplete?: string;
  inputMode?: InputHTMLAttributes<HTMLInputElement>["inputMode"];
  min?: number;
  max?: number;
  step?: number;
  disabled?: boolean;
  value: string;
  onChange: (event: ChangeEvent<HTMLInputElement>) => void;
  onKeyDown?: (event: KeyboardEvent<HTMLInputElement>) => void;
  hint?: string;
  error?: string;
  required?: boolean;
  inputRef?: Ref<HTMLInputElement>;
}

export function FormField({
  id,
  name,
  label,
  type,
  autoComplete,
  inputMode,
  min,
  max,
  step,
  disabled,
  value,
  onChange,
  onKeyDown,
  hint,
  error,
  required,
  inputRef,
}: FormFieldProps) {
  const hintId = hint ? `${id}-hint` : undefined;
  const errorId = error ? `${id}-error` : undefined;
  const describedBy = [errorId, hintId].filter(Boolean).join(" ") || undefined;

  return (
    <div className={styles.field}>
      <label className={styles.label} htmlFor={id}>
        {label}
      </label>
      {hint ? (
        <p className={styles.hint} id={hintId}>
          {hint}
        </p>
      ) : null}
      <input
        ref={inputRef}
        id={id}
        name={name}
        type={type}
        autoComplete={autoComplete}
        inputMode={inputMode}
        min={min}
        max={max}
        step={step}
        disabled={disabled}
        value={value}
        onChange={onChange}
        onKeyDown={onKeyDown}
        required={required}
        aria-invalid={error ? true : undefined}
        aria-describedby={describedBy}
        className={error ? `${styles.input} ${styles.inputInvalid}` : styles.input}
      />
      {error ? (
        <p className={styles.error} id={errorId}>
          {error}
        </p>
      ) : null}
    </div>
  );
}
