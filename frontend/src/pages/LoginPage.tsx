import { useMutation, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useEffect, useState } from "react";
import { Link, useNavigate } from "react-router";

import { login, loginDemo } from "../api/auth";
import { setBootstrapUser, useBootstrapQuery } from "../api/bootstrap";
import { AuthCard } from "../components/AuthCard";
import { Button } from "../components/Button";
import { FormField } from "../components/FormField";
import { FormMessage } from "../components/FormMessage";
import { useFormErrors } from "../hooks/useFormErrors";
import styles from "./AuthForm.module.css";

const LOGIN_FIELDS = ["email", "password"] as const;

export function LoginPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { data: bootstrap } = useBootstrapQuery();

  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const { fieldErrors, formError, fieldRefs, formErrorRef, beginSubmit, handleError } =
    useFormErrors(LOGIN_FIELDS);

  useEffect(() => {
    document.title = "Sign in - Meal Planner";
  }, []);

  const loginMutation = useMutation({
    mutationFn: login,
    onSuccess(user) {
      setBootstrapUser(queryClient, user);
      void navigate("/");
    },
    onError(error) {
      handleError(error);
    },
  });

  const demoLoginMutation = useMutation({
    mutationFn: loginDemo,
    onSuccess(user) {
      setBootstrapUser(queryClient, user);
      void navigate("/");
    },
    onError(error) {
      handleError(error, []);
    },
  });

  const isBusy = loginMutation.isPending || demoLoginMutation.isPending;

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!beginSubmit(isBusy)) {
      return;
    }
    loginMutation.mutate({ email: email.trim(), password });
  }

  function handleDemoLogin() {
    if (!beginSubmit(isBusy)) {
      return;
    }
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
          inputRef={fieldRefs.email}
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
          inputRef={fieldRefs.password}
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
