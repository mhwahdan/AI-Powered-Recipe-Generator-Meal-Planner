import type { RefObject } from "react";

import { RATING_STARS, formatStarOptionLabel, formatStarRatingText } from "../recipes/format";
import styles from "./RecipeRatingForm.module.css";

export interface StarRatingInputProps {
  selectedStars: number | null;
  disabled: boolean;
  error?: string;
  firstStarRef: RefObject<HTMLInputElement | null>;
  registerStarsFieldRef: (element: HTMLElement | null) => void;
  onChange: (stars: number) => void;
}

export function StarRatingInput({
  selectedStars,
  disabled,
  error,
  firstStarRef,
  registerStarsFieldRef,
  onChange,
}: StarRatingInputProps) {
  const errorId = error ? "recipe-rating-stars-error" : undefined;

  return (
    <fieldset
      className={styles.starFieldset}
      aria-invalid={error ? true : undefined}
      aria-describedby={errorId}
    >
      <legend className={styles.legend}>Your rating</legend>
      <div className={styles.starGroup}>
        {RATING_STARS.map((star) => {
          const inputId = `recipe-rating-star-${star}`;
          const isSelected = selectedStars === star;
          const isFilled = selectedStars !== null && star <= selectedStars;
          return (
            <div key={star} className={styles.starItem}>
              <input
                ref={
                  star === 1
                    ? (el) => {
                        firstStarRef.current = el;
                        registerStarsFieldRef(el);
                      }
                    : undefined
                }
                id={inputId}
                type="radio"
                name="stars"
                value={star}
                checked={isSelected}
                disabled={disabled}
                className={styles.radioInput}
                onChange={() => onChange(star)}
              />
              <label htmlFor={inputId} className={styles.starOption}>
                <span className={styles.starGlyph} aria-hidden="true">
                  {isFilled ? "★" : "☆"}
                </span>
                <span className={styles.srOnly}>{formatStarOptionLabel(star)}</span>
              </label>
            </div>
          );
        })}
        {selectedStars !== null ? (
          <span className={styles.starSummary} aria-hidden="true">
            {formatStarRatingText(selectedStars)}
          </span>
        ) : null}
      </div>
      {error ? (
        <p id={errorId} className={styles.error}>
          {error}
        </p>
      ) : null}
    </fieldset>
  );
}
