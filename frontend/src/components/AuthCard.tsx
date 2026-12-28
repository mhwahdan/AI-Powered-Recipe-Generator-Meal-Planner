import type { ReactNode } from "react";

import { BrandMark } from "./BrandMark";
import styles from "./AuthCard.module.css";

export interface AuthCardProps {
  title: string;
  subtitle?: string;
  brand?: string;
  footer?: ReactNode;
  children: ReactNode;
}

export function AuthCard({
  title,
  subtitle,
  brand = "Meal Planner",
  footer,
  children,
}: AuthCardProps) {
  return (
    <main className={styles.page}>
      <div className={styles.intro}>
        {brand ? (
          <p className={styles.brand}>
            <BrandMark />
            {brand}
          </p>
        ) : null}
        <p className={styles.pitch}>Cook with what you already have.</p>
        <p className={styles.pitchDetail}>
          List what&apos;s in your kitchen and get recipes for tonight, or a plan for the whole
          week.
        </p>
      </div>
      <div className={styles.card}>
        <header className={styles.header}>
          <h1 className={styles.title} tabIndex={-1}>
            {title}
          </h1>
          {subtitle ? <p className={styles.subtitle}>{subtitle}</p> : null}
        </header>
        <div className={styles.body}>{children}</div>
        {footer ? <footer className={styles.footer}>{footer}</footer> : null}
      </div>
    </main>
  );
}
