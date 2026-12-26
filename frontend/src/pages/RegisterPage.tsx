import { useMutation, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useEffect, useRef, useState } from "react";
import { Link, useNavigate } from "react-router";

import { register } from "../api/auth";
import { setBootstrapUser } from "../api/bootstrap";
import { extractFormErrors } from "../api/errors";
import { AuthCard } from "../components/AuthCard";
import { Button } from "../components/Button";
import { FormField } from "../components/FormField";
import { FormMessage } from "../components/FormMessage";
import styles from "./AuthForm.module.css";

const REGISTER_FIELDS = ["email", "password"] as const;
type RegisterField = (typeof REGISTER_FIELDS)[number];
type ErrorFocusTarget = RegisterField | "form";

export function RegisterPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();

  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [fieldErrors, setFieldErrors] = useState<Partial<Record<RegisterField, string>>>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [errorFocusCount, setErrorFocusCount] = useState(0);

  const submittingRef = useRef(false);
  const errorFocusTargetRef = useRef<ErrorFocusTarget | null>(null);
  const emailInputRef = useRef<HTMLInputElement>(null);
  const passwordInputRef = useRef<HTMLInputElement>(null);
  const formErrorRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    document.title = "Create an account - Meal Planner";
  }, []);

  useEffect(() => {
    if (errorFocusCount === 0) {
      return;
    }
    const target = errorFocusTargetRef.current;
    errorFocusTargetRef.current = null;
    if (target === "email") {
      emailInputRef.current?.focus();
    } else if (target === "password") {
      passwordInputRef.current?.focus();
    } else if (target === "form") {
      formErrorRef.current?.focus();
    }
  }, [errorFocusCount]);

  const registerMutation = useMutation({
    mutationFn: register,
    onSuccess(user) {
      setBootstrapUser(queryClient, user);
      void navigate("/");
    },
    onError(error) {
      submittingRef.current = false;
      const extracted = extractFormErrors(error, REGISTER_FIELDS);
      setFieldErrors(extracted.fieldErrors);
      setFormError(extracted.formError);

      if (extracted.fieldErrors.email) {
        errorFocusTargetRef.current = "email";
      } else if (extracted.fieldErrors.password) {
        errorFocusTargetRef.current = "password";
      } else {
        errorFocusTargetRef.current = "form";
      }
      setErrorFocusCount((count) => count + 1);
    },
  });

  const isBusy = registerMutation.isPending;

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (submittingRef.current || isBusy) {
      return;
    }
    submittingRef.current = true;
    setFieldErrors({});
    setFormError(null);
    registerMutation.mutate({ email: email.trim(), password });
  }

  return (
    <AuthCard
      title="Create an account"
      footer={
        <>
          Already have an account? <Link to="/login">Sign in</Link>
        </>
      }
    >
      <form className={styles.form} onSubmit={handleSubmit} noValidate>
        {formError ? (
          <FormMessage variant="error" messageRef={formErrorRef}>
            {formError}
          </FormMessage>
        ) : null}

        <FormField
          id="register-email"
          name="email"
          label="Email"
          type="email"
          autoComplete="email"
          value={email}
          onChange={(event) => setEmail(event.target.value)}
          error={fieldErrors.email}
          required
          inputRef={emailInputRef}
        />

        <FormField
          id="register-password"
          name="password"
          label="Password"
          type="password"
          autoComplete="new-password"
          hint="At least 8 characters."
          value={password}
          onChange={(event) => setPassword(event.target.value)}
          error={fieldErrors.password}
          required
          inputRef={passwordInputRef}
        />

        <Button
          type="submit"
          variant="primary"
          disabled={isBusy}
          loading={registerMutation.isPending}
          loadingLabel="Creating account..."
        >
          Create account
        </Button>
      </form>
    </AuthCard>
  );
}
