import type { RecipeContent } from "../api/recipes";
import {
  formatCalories,
  formatDietLabel,
  formatDuration,
  formatServings,
  parseInstructionSteps,
} from "../recipes/format";
import { RecipePhoto } from "./RecipePhoto";
import styles from "./RecipeDetails.module.css";

export interface RecipeDetailsProps {
  recipe: RecipeContent;
  headingLevel?: "h2" | "h3" | "h4";
}

export function RecipeDetails({ recipe, headingLevel = "h2" }: RecipeDetailsProps) {
  const duration = formatDuration(recipe.total_minutes);
  const steps = parseInstructionSteps(recipe.instructions);
  const SectionHeading = headingLevel;

  return (
    <div className={styles.details}>
      <div className={styles.photo}>
        <RecipePhoto photo={recipe.photo} />
      </div>
      <div className={styles.facts}>
        <div className={styles.meta}>
          {duration ? <span className={styles.metaItem}>{duration}</span> : null}
          <span className={styles.metaItem}>{formatServings(recipe.servings)}</span>
          {recipe.calories_per_serving ? (
            <span className={styles.metaItem}>
              {formatCalories(recipe.calories_per_serving)} per serving (estimate)
            </span>
          ) : null}
        </div>

        {recipe.dietary_tags.length > 0 ? (
          <ul className={styles.tags} aria-label="Dietary tags">
            {recipe.dietary_tags.map((tag) => (
              <li key={tag} className={styles.tag}>
                {formatDietLabel(tag)}
              </li>
            ))}
          </ul>
        ) : null}
      </div>

      <section className={`${styles.section} ${styles.ingredients}`}>
        <SectionHeading className={styles.heading}>Ingredients</SectionHeading>
        <ul className={styles.list}>
          {recipe.ingredients.map((ingredient, index) => (
            <li key={`${ingredient.name}-${index}`} className={styles.ingredient}>
              <span className={styles.ingredientName}>{ingredient.name}</span>
              {ingredient.quantity ? (
                <span className={styles.ingredientQuantity}>{ingredient.quantity}</span>
              ) : null}
            </li>
          ))}
        </ul>
      </section>

      <section className={`${styles.section} ${styles.method}`}>
        <SectionHeading className={styles.heading}>Instructions</SectionHeading>
        <ol className={styles.orderedList}>
          {steps.map((step, index) => (
            <li key={index} className={styles.step}>
              {step}
            </li>
          ))}
        </ol>
      </section>
    </div>
  );
}
