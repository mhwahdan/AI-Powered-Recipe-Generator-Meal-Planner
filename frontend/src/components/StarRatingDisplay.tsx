import { formatStarRatingText } from "../recipes/format";
import styles from "./StarRatingDisplay.module.css";

export interface StarRatingDisplayProps {
  stars: number;
}

export function StarRatingDisplay({ stars }: StarRatingDisplayProps) {
  const clamped = Math.max(0, Math.min(5, Math.round(stars)));
  const visualStars = `${"★".repeat(clamped)}${"☆".repeat(5 - clamped)}`;

  return (
    <span className={styles.rating}>
      <span className={styles.stars} aria-hidden="true">
        {visualStars}
      </span>
      <span className={styles.text}>{formatStarRatingText(clamped)}</span>
    </span>
  );
}
