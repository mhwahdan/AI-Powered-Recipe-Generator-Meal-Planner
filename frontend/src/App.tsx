import { QueryClientProvider } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { BrowserRouter, Route, Routes } from "react-router";

import { useBootstrapQuery } from "./api/bootstrap";
import { getErrorMessage } from "./api/errors";
import { queryClient } from "./api/queryClient";
import { AuthCard } from "./components/AuthCard";
import { Button } from "./components/Button";
import { FormMessage } from "./components/FormMessage";
import { HomePlaceholderPage } from "./pages/HomePlaceholderPage";
import { LoginPage } from "./pages/LoginPage";
import { RegisterPage } from "./pages/RegisterPage";
import styles from "./App.module.css";

function BootstrapGate() {
  const { isPending, isError, error, isFetching, errorUpdatedAt, refetch } = useBootstrapQuery();
  const errorRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (isError) {
      errorRef.current?.focus();
    }
  }, [isError, errorUpdatedAt]);

  if (isPending) {
    return (
      <AuthCard title="Meal Planner">
        <p className={styles.loading} role="status" aria-live="polite">
          <span className={styles.spinner} aria-hidden="true" />
          <span>Loading...</span>
        </p>
      </AuthCard>
    );
  }

  if (isError) {
    return (
      <AuthCard title="Meal Planner">
        <FormMessage variant="error" messageRef={errorRef}>
          {getErrorMessage(error)}
        </FormMessage>
        <Button
          type="button"
          variant="primary"
          loading={isFetching}
          loadingLabel="Retrying..."
          onClick={() => void refetch()}
        >
          Try again
        </Button>
      </AuthCard>
    );
  }

  return (
    <Routes>
      <Route path="/" element={<HomePlaceholderPage />} />
      <Route path="/login" element={<LoginPage />} />
      <Route path="/register" element={<RegisterPage />} />
      <Route path="*" element={<HomePlaceholderPage />} />
    </Routes>
  );
}

export function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <BootstrapGate />
      </BrowserRouter>
    </QueryClientProvider>
  );
}
