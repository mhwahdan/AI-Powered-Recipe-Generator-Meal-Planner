import { useEffect } from "react";
import { Link } from "react-router";

import styles from "./NotFoundPage.module.css";

export function NotFoundPage() {
  useEffect(() => {
    document.title = "Page not found - Meal Planner";
  }, []);

  return (
    <section className={styles.card}>
      <h1 className={styles.title} tabIndex={-1}>
        Page not found
      </h1>
      <p className={styles.text}>The page you are looking for doesn&apos;t exist.</p>
      <p className={styles.linkRow}>
        <Link to="/">Go back home</Link>
      </p>
    </section>
  );
}
