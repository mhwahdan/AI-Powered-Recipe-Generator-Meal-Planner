import { useEffect } from "react";
import { Link } from "react-router";

import { useBootstrapQuery } from "../api/bootstrap";
import { AuthCard } from "../components/AuthCard";
import styles from "./HomePlaceholderPage.module.css";

export function HomePlaceholderPage() {
  const { data: bootstrap } = useBootstrapQuery();

  useEffect(() => {
    document.title = "Meal Planner";
  }, []);

  return (
    <AuthCard title="Meal Planner">
      {bootstrap?.user ? (
        <p className={styles.text}>Signed in as {bootstrap.user.email}</p>
      ) : (
        <>
          <p className={styles.text}>Not signed in.</p>
          <div className={styles.links}>
            <Link to="/login">Sign in</Link>
            <Link to="/register">Create an account</Link>
          </div>
        </>
      )}
    </AuthCard>
  );
}
