import { useMutation, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useEffect, useRef, useState } from "react";
import { Link, useNavigate } from "react-router";

import { login, loginDemo } from "../api/auth";
import { setBootstrapUser, useBootstrapQuery } from "../api/bootstrap";
import { extractFormErrors } from "../api/errors";
import { AuthCard } from "../components/AuthCard";
import { Button } from "../components/Button";
import { FormField } from "../components/FormField";
import { FormMessage } from "../components/FormMessage";
import styles from "./AuthForm.module.css";

const LOGIN_FIELDS = ["email", "password"] as const;
type LoginField = (typeof LOGIN_FIELDS)[number];
type ErrorFocusTarget = LoginField | "form";

export function LoginPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { data: bootstrap } = useBootstrapQuery();

  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [fieldErrors, setFieldErrors] = useState<Partial<Record<LoginField, string>>>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [errorFocusCount, setErrorFocusCount] = useState(0);

  const submittingRef = useRef(false);
  const errorFocusTargetRef = useRef<ErrorFocusTarget | null>(null);
  const emailInputRef = useRef<HTMLInputElement>(null);
  const passwordInputRef = useRef<HTMLInputElement>(null);
  const formErrorRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    document.title = "Sign in - Meal Planner";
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

  function handleAuthError(error: unknown, knownFields: readonly LoginField[]) {
    submittingRef.current = false;
    const extracted = extractFormErrors(error, knownFields);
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
  }

  const loginMutation = useMutation({
    mutationFn: login,
    onSuccess(user) {
      setBootstrapUser(queryClient, user);
      void navigate("/");
    },
    onError(error) {
      handleAuthError(error, LOGIN_FIELDS);
    },
  });

  const demoLoginMutation = useMutation({
    mutationFn: loginDemo,
    onSuccess(user) {
      setBootstrapUser(queryClient, user);
      void navigate("/");
    },
    onError(error) {
      handleAuthError(error, []);
    },
  });

  const isBusy = loginMutation.isPending || demoLoginMutation.isPending;

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (submittingRef.current || isBusy) {
      return;
    }
    submittingRef.current = true;
    setFieldErrors({});
    setFormError(null);
    loginMutation.mutate({ email: email.trim(), password });
  }

  function handleDemoLogin() {
    if (submittingRef.current || isBusy) {
      return;
    }
    submittingRef.current = true;
    setFieldErrors({});
    setFormError(null);
    demoLoginMutation.mutate();
  }

  return (
    <AuthCard
      title="Sign in"
      footer={
        <>
          Don&apos;t have an account? <Link to="/register">Create an account</Link>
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
          id="login-email"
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
          id="login-password"
          name="password"
          label="Password"
          type="password"
          autoComplete="current-password"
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
          loading={loginMutation.isPending}
          loadingLabel="Signing in..."
        >
          Sign in
        </Button>
      </form>

      {bootstrap?.demo_account_enabled === true ? (
        <>
          <div className={styles.divider} aria-hidden="true">
            <span>or</span>
          </div>
          <Button
            type="button"
            variant="secondary"
            disabled={isBusy}
            loading={demoLoginMutation.isPending}
            loadingLabel="Signing in to demo..."
            onClick={handleDemoLogin}
          >
            Try the demo account
          </Button>
        </>
      ) : null}
    </AuthCard>
  );
}
