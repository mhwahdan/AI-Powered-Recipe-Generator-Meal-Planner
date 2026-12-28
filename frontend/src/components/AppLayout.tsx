import { useMutation, useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useEffect, useRef, useState } from "react";
import { Link, NavLink, Outlet, useLocation, useNavigate } from "react-router";

import { logout } from "../api/auth";
import { clearSessionAfterLogout, useBootstrapQuery } from "../api/bootstrap";
import { getErrorMessage } from "../api/errors";
import { Button } from "./Button";
import { FormMessage } from "./FormMessage";
import { BrandMark } from "./BrandMark";
import styles from "./AppLayout.module.css";

interface LogoutErrorState {
  message: string;
  pathname: string;
}

export interface AppLayoutProps {
  children?: ReactNode;
}

export function AppLayout({ children }: AppLayoutProps = {}) {
  const location = useLocation();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { data: bootstrap } = useBootstrapQuery();

  const [logoutError, setLogoutError] = useState<LogoutErrorState | null>(null);
  const [errorFocusCount, setErrorFocusCount] = useState(0);
  const signingOutRef = useRef(false);
  const logoutErrorRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    return () => {
      signingOutRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (errorFocusCount > 0) {
      logoutErrorRef.current?.focus();
    }
  }, [errorFocusCount]);

  const logoutMutation = useMutation({
    mutationFn: logout,
    onSuccess() {
      clearSessionAfterLogout(queryClient);
      void navigate("/login", { replace: true });
    },
    onError(error) {
      signingOutRef.current = false;
      setLogoutError({
        message: getErrorMessage(error),
        pathname: location.pathname,
      });
      setErrorFocusCount((count) => count + 1);
    },
  });

  const isSigningOut = logoutMutation.isPending;
  const activeLogoutError =
    logoutError && logoutError.pathname === location.pathname ? logoutError.message : null;

  function handleSignOut() {
    if (signingOutRef.current || isSigningOut) {
      return;
    }
    signingOutRef.current = true;
    setLogoutError(null);
    logoutMutation.mutate();
  }

  return (
    <div className={styles.shell}>
      <a href="#main-content" className={styles.skipLink}>
        Skip to content
      </a>

      <header className={styles.header}>
        <div className={styles.headerInner}>
          <Link to="/" className={styles.brand}>
            <BrandMark />
            Meal Planner
          </Link>

          <nav aria-label="Main" className={styles.nav}>
            <NavLink
              to="/"
              end
              className={({ isActive }) =>
                isActive ? `${styles.navLink} ${styles.navLinkActive}` : styles.navLink
              }
            >
              Generate
            </NavLink>
            <NavLink
              to="/recipes"
              end
              className={({ isActive }) =>
                isActive ? `${styles.navLink} ${styles.navLinkActive}` : styles.navLink
              }
            >
              Saved recipes
            </NavLink>
            <NavLink
              to="/meal-plans"
              end
              className={({ isActive }) =>
                isActive ? `${styles.navLink} ${styles.navLinkActive}` : styles.navLink
              }
            >
              Meal plans
            </NavLink>
            <NavLink
              to="/stats"
              end
              className={({ isActive }) =>
                isActive ? `${styles.navLink} ${styles.navLinkActive}` : styles.navLink
              }
            >
              Stats
            </NavLink>
          </nav>

          <div className={styles.account}>
            {bootstrap?.user ? <span className={styles.email}>{bootstrap.user.email}</span> : null}
            <Button
              type="button"
              variant="onBrand"
              fullWidth={false}
              disabled={isSigningOut}
              loading={isSigningOut}
              loadingLabel="Signing out..."
              onClick={handleSignOut}
            >
              Sign out
            </Button>
          </div>
        </div>
      </header>

      <div className={styles.content}>
        {bootstrap?.sample_mode === true ? (
          <div className={styles.sampleNotice} role="note">
            Sample mode is on. Recipes are sample data because no Gemini API key is set.
          </div>
        ) : null}

        {activeLogoutError ? (
          <FormMessage variant="error" messageRef={logoutErrorRef}>
            {activeLogoutError}
          </FormMessage>
        ) : null}

        <main id="main-content" tabIndex={-1} className={styles.main}>
          {children ?? <Outlet />}
        </main>
      </div>
    </div>
  );
}
