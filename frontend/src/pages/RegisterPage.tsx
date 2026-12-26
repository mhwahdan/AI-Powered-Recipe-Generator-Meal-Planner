import { useMutation, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useEffect, useState } from "react";
import { Link, useNavigate } from "react-router";

import { register } from "../api/auth";
import { setBootstrapUser } from "../api/bootstrap";
import { AuthCard } from "../components/AuthCard";
import { Button } from "../components/Button";
import { FormField } from "../components/FormField";
import { FormMessage } from "../components/FormMessage";
import { useFormErrors } from "../hooks/useFormErrors";
import styles from "./AuthForm.module.css";

const REGISTER_FIELDS = ["email", "password"] as const;

export function RegisterPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();

  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const { fieldErrors, formError, fieldRefs, formErrorRef, beginSubmit, handleError } =
    useFormErrors(REGISTER_FIELDS);

  useEffect(() => {
    document.title = "Create an account - Meal Planner";
  }, []);

  const registerMutation = useMutation({
    mutationFn: register,
    onSuccess(user) {
      setBootstrapUser(queryClient, user);
      void navigate("/");
    },
    onError(error) {
      handleError(error);
    },
  });

  const isBusy = registerMutation.isPending;

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!beginSubmit(isBusy)) {
      return;
    }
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
          inputRef={fieldRefs.email}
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
          inputRef={fieldRefs.password}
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
