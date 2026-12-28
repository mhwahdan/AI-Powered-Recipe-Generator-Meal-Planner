import { useEffect } from "react";
import { Link } from "react-router";

import { AuthCard } from "../components/AuthCard";
import { Card } from "../components/Card";
import styles from "./NotFoundPage.module.css";

export interface NotFoundPageProps {
  standalone?: boolean;
}

export function NotFoundPage({ standalone = false }: NotFoundPageProps) {
  useEffect(() => {
    document.title = "Page not found - Meal Planner";
  }, []);

  const content = (
    <>
      <p className={styles.text}>The page you are looking for doesn&apos;t exist.</p>
      <p className={styles.action}>
        <Link to="/">Go back home</Link>
      </p>
    </>
  );

  if (standalone) {
    return <AuthCard title="Page not found">{content}</AuthCard>;
  }

  return <Card title="Page not found">{content}</Card>;
}
