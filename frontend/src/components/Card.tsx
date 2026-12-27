import type { ReactNode, Ref } from "react";

import styles from "./Card.module.css";

export interface CardProps {
  title: string;
  headingRef?: Ref<HTMLHeadingElement>;
  children: ReactNode;
}

export function Card({ title, headingRef, children }: CardProps) {
  return (
    <section className={styles.card}>
      <h1 ref={headingRef} className={styles.title} tabIndex={-1}>
        {title}
      </h1>
      {children}
    </section>
  );
}
