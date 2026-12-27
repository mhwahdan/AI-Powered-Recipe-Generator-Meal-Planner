import { QueryClientProvider } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import {
  BrowserRouter,
  Navigate,
  Outlet,
  Route,
  Routes,
  useLocation,
  useNavigate,
} from "react-router";

import {
  bootstrapQueryKey,
  clearNonBootstrapCache,
  clearSignedOutRedirect,
  isSignedOutRedirect,
  useBootstrapQuery,
} from "./api/bootstrap";
import { getErrorMessage } from "./api/errors";
import { queryClient, setNotAuthenticatedHandler } from "./api/queryClient";
import { AppLayout } from "./components/AppLayout";
import { AuthCard } from "./components/AuthCard";
import { Button } from "./components/Button";
import { FormMessage } from "./components/FormMessage";
import { GeneratePage } from "./pages/GeneratePage";
import { LoginPage } from "./pages/LoginPage";
import { MealPlanDetailPage } from "./pages/MealPlanDetailPage";
import { MealPlansPage } from "./pages/MealPlansPage";
import { NotFoundPage } from "./pages/NotFoundPage";
import { RecipeDetailPage } from "./pages/RecipeDetailPage";
import { RecipesPage } from "./pages/RecipesPage";
import { RegisterPage } from "./pages/RegisterPage";
import { StatsPage } from "./pages/StatsPage";
import { buildAuthPath, getNextFromSearch } from "./routing/safeNext";
import styles from "./App.module.css";

function RedirectIfAuthenticated() {
  const location = useLocation();
  const { data: bootstrap } = useBootstrapQuery();

  useEffect(() => {
    clearSignedOutRedirect();
  }, []);

  if (bootstrap?.user) {
    return <Navigate to={getNextFromSearch(location.search)} replace />;
  }

  return <Outlet />;
}

function RequireAuth() {
  const location = useLocation();
  const { data: bootstrap } = useBootstrapQuery();

  if (!bootstrap?.user) {
    const target = `${location.pathname}${location.search}${location.hash}`;
    const to = isSignedOutRedirect() ? "/login" : buildAuthPath("/login", target);
    return <Navigate to={to} replace />;
  }

  return <AppLayout />;
}

function NotFoundRoute() {
  const { data: bootstrap } = useBootstrapQuery();

  if (bootstrap?.user) {
    return (
      <AppLayout>
        <NotFoundPage />
      </AppLayout>
    );
  }

  return <NotFoundPage standalone />;
}

function RouteFocusManager() {
  const location = useLocation();
  const previousPathnameRef = useRef(location.pathname);

  useEffect(() => {
    if (previousPathnameRef.current === location.pathname) {
      return;
    }
    previousPathnameRef.current = location.pathname;
    if (location.hash === "#main-content") {
      return;
    }
    const target =
      document.querySelector<HTMLElement>("h1[tabindex='-1']") ??
      document.getElementById("main-content");
    target?.focus();
  }, [location.pathname, location.hash]);

  return null;
}

function BootstrapGate() {
  const navigate = useNavigate();
  const { isPending, isError, error, isFetching, errorUpdatedAt, refetch } = useBootstrapQuery();
  const errorRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    setNotAuthenticatedHandler(() => {
      const target = `${window.location.pathname}${window.location.search}${window.location.hash}`;
      void navigate(buildAuthPath("/login", target), { replace: true });
    });
    return () => {
      setNotAuthenticatedHandler(null);
    };
  }, [navigate]);

  useEffect(() => {
    function handlePageShow(event: PageTransitionEvent) {
      if (!event.persisted) {
        return;
      }
      clearNonBootstrapCache(queryClient);
      void queryClient.resetQueries({ queryKey: bootstrapQueryKey });
    }
    window.addEventListener("pageshow", handlePageShow);
    return () => {
      window.removeEventListener("pageshow", handlePageShow);
    };
  }, []);

  useEffect(() => {
    if (isPending || isError) {
      document.title = "Meal Planner";
    }
  }, [isPending, isError]);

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
    <>
      <RouteFocusManager />
      <Routes>
        <Route element={<RedirectIfAuthenticated />}>
          <Route path="/login" element={<LoginPage />} />
          <Route path="/register" element={<RegisterPage />} />
        </Route>
        <Route element={<RequireAuth />}>
          <Route path="/" element={<GeneratePage />} />
          <Route path="/recipes" element={<RecipesPage />} />
          <Route path="/recipes/:recipeId" element={<RecipeDetailPage />} />
          <Route path="/meal-plans" element={<MealPlansPage />} />
          <Route path="/meal-plans/:planId" element={<MealPlanDetailPage />} />
          <Route path="/stats" element={<StatsPage />} />
        </Route>
        <Route path="*" element={<NotFoundRoute />} />
      </Routes>
    </>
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
