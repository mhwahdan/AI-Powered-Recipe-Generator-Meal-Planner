import { useEffect } from "react";

import { useBootstrapQuery } from "../api/bootstrap";
import styles from "./HomePage.module.css";

export function HomePage() {
  const { data: bootstrap } = useBootstrapQuery();

  useEffect(() => {
    document.title = "Meal Planner";
  }, []);

  return (
    <section className={styles.card}>
      <h1 className={styles.title} tabIndex={-1}>
        Welcome to Meal Planner
      </h1>
      <p className={styles.text}>
        {bootstrap?.user
          ? `Hello ${bootstrap.user.email}, glad you are here.`
          : "Glad you are here."}
      </p>
      <p className={styles.text}>
        Your account is ready. This is your home for planning meals and keeping recipes in one
        place.
      </p>
    </section>
  );
}
