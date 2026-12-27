import type { RefObject } from "react";

import type { Job } from "../api/mealPlans";
import styles from "./MealPlanProgress.module.css";

export interface MealPlanProgressProps {
  job: Job;
  progressRef: RefObject<HTMLDivElement | null>;
}

export function MealPlanProgress({ job, progressRef }: MealPlanProgressProps) {
  return (
    <div
      ref={progressRef}
      tabIndex={-1}
      role="status"
      aria-live="polite"
      className={styles.progressBox}
    >
      <div className={styles.progressHeader}>
        <span className={styles.spinner} aria-hidden="true" />
        <h2 className={styles.progressTitle}>
          {job.status === "queued"
            ? "Your weekly meal plan is queued"
            : "Generating your weekly meal plan"}
        </h2>
      </div>
      <p className={styles.progressText}>
        This can take a couple of minutes. Leaving or reloading the page is fine — come back here
        anytime to check your progress.
      </p>
    </div>
  );
}
