import { useEffect, useMemo, useRef, useState } from "react";

import { extractFormErrors } from "../api/errors";

type FocusTarget<TField extends string> =
  { kind: "field"; field: TField } | { kind: "form" } | null;

export function useFormErrors<TField extends string>(fields: readonly TField[]) {
  const [fieldErrors, setFieldErrors] = useState<Partial<Record<TField, string>>>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [errorFocusCount, setErrorFocusCount] = useState(0);

  const submittingRef = useRef(false);
  const errorFocusTargetRef = useRef<FocusTarget<TField>>(null);
  const fieldElementsRef = useRef<Partial<Record<TField, HTMLElement | null>>>({});
  const formErrorRef = useRef<HTMLDivElement>(null);

  const fieldRefs = useMemo(() => {
    const refs = {} as Record<TField, (element: HTMLElement | null) => void>;
    for (const field of fields) {
      refs[field] = (element: HTMLElement | null) => {
        fieldElementsRef.current[field] = element;
      };
    }
    return refs;
  }, [fields]);

  useEffect(() => {
    return () => {
      submittingRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (errorFocusCount === 0) {
      return;
    }
    const target = errorFocusTargetRef.current;
    errorFocusTargetRef.current = null;
    if (target?.kind === "field") {
      fieldElementsRef.current[target.field]?.focus();
    } else if (target?.kind === "form") {
      formErrorRef.current?.focus();
    }
  }, [errorFocusCount]);

  function beginSubmit(isBusy: boolean): boolean {
    if (submittingRef.current || isBusy) {
      return false;
    }
    submittingRef.current = true;
    setFieldErrors({});
    setFormError(null);
    return true;
  }

  function finishSubmit(): void {
    submittingRef.current = false;
  }

  function setFieldError(field: TField, message: string | undefined): void {
    setFieldErrors((current) => {
      if (message === undefined) {
        if (current[field] === undefined) {
          return current;
        }
        const next = { ...current };
        delete next[field];
        return next;
      }
      return { ...current, [field]: message };
    });
  }

  function clearErrors(): void {
    setFieldErrors({});
    setFormError(null);
  }

  function showFormError(message: string): void {
    submittingRef.current = false;
    setFieldErrors({});
    setFormError(message);
    errorFocusTargetRef.current = { kind: "form" };
    setErrorFocusCount((count) => count + 1);
  }

  function handleError(
    error: unknown,
    knownFields: readonly TField[] = fields,
    overrideMessage?: string,
  ): void {
    submittingRef.current = false;
    const extracted = extractFormErrors(error, knownFields);
    setFieldErrors(extracted.fieldErrors);
    setFormError(
      overrideMessage !== undefined && extracted.formError !== null
        ? overrideMessage
        : extracted.formError,
    );

    const firstErrorField = knownFields.find((field) => extracted.fieldErrors[field]);
    errorFocusTargetRef.current = firstErrorField
      ? { kind: "field", field: firstErrorField }
      : { kind: "form" };
    setErrorFocusCount((count) => count + 1);
  }

  return {
    fieldErrors,
    formError,
    fieldRefs,
    formErrorRef,
    beginSubmit,
    finishSubmit,
    setFieldError,
    clearErrors,
    showFormError,
    handleError,
  };
}
