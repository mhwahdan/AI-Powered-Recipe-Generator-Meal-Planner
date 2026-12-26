import type { ReactNode } from "react";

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
      <div className={styles.card}>
        <header className={styles.header}>
          {brand ? <p className={styles.brand}>{brand}</p> : null}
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
