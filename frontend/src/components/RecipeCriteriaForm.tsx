import { type FormEvent, type RefObject, useMemo, useRef } from "react";

import type { Diet } from "../api/recipes";
import {
  DEFAULT_SERVINGS,
  DIET_OPTIONS,
  MAX_NOTES_LENGTH,
  MAX_SERVINGS,
  MIN_SERVINGS,
  type RecipeCriteriaField,
  type RecipeCriteriaValues,
  parseServings,
  validateNewIngredient,
} from "../recipes/format";
import { useDraftState } from "../hooks/useDraftState";
import { Button } from "./Button";
import { FormField } from "./FormField";
import { FormMessage } from "./FormMessage";
import { IngredientListField } from "./IngredientListField";
import styles from "./RecipeCriteriaForm.module.css";

export interface RecipeCriteriaFormProps {
  /** Separates the values kept for each page that uses this form. */
  draftName: string;
  submitLabel: string;
  loadingLabel: string;
  isSubmitting: boolean;
  disabled?: boolean;
  statusMessage?: string;
  formError: string | null;
  fieldErrors: Partial<Record<RecipeCriteriaField, string>>;
  fieldRefs: Record<RecipeCriteriaField, (element: HTMLElement | null) => void>;
  formErrorRef: RefObject<HTMLDivElement | null>;
  onFieldError: (field: RecipeCriteriaField, message: string | undefined) => void;
  onSubmit: (values: RecipeCriteriaValues) => boolean;
}

export function RecipeCriteriaForm({
  draftName,
  submitLabel,
  loadingLabel,
  isSubmitting,
  disabled = false,
  statusMessage,
  formError,
  fieldErrors,
  fieldRefs,
  formErrorRef,
  onFieldError,
  onSubmit,
}: RecipeCriteriaFormProps) {
  const [ingredientInput, setIngredientInput] = useDraftState(`${draftName}.ingredientInput`, "");
  const [ingredients, setIngredients] = useDraftState<string[]>(`${draftName}.ingredients`, []);
  const [preferences, setPreferences] = useDraftState<Diet[]>(`${draftName}.preferences`, []);
  const [notes, setNotes] = useDraftState(`${draftName}.notes`, "");
  const [servingsInput, setServingsInput] = useDraftState(
    `${draftName}.servings`,
    String(DEFAULT_SERVINGS),
  );

  const ingredientInputRef = useRef<HTMLElement | null>(null);
  const servingsInputRef = useRef<HTMLInputElement>(null);
  const notesRef = useRef<HTMLTextAreaElement | null>(null);

  const setIngredientFieldRef = useMemo(
    () => (element: HTMLElement | null) => {
      ingredientInputRef.current = element;
      fieldRefs.ingredients(element);
    },
    [fieldRefs],
  );

  const setServingsFieldRef = useMemo(
    () => (element: HTMLInputElement | null) => {
      servingsInputRef.current = element;
      fieldRefs.servings(element);
    },
    [fieldRefs],
  );

  const controlsDisabled = isSubmitting || disabled;
  const hasInput =
    ingredients.length > 0 ||
    ingredientInput.trim().length > 0 ||
    preferences.length > 0 ||
    notes.trim().length > 0;

  function handleTogglePreference(diet: Diet) {
    setPreferences((current) =>
      current.includes(diet) ? current.filter((item) => item !== diet) : [...current, diet],
    );
    onFieldError("dietary_preferences", undefined);
    onFieldError("ingredients", undefined);
  }

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!hasInput || controlsDisabled) {
      return;
    }

    let nextIngredients = ingredients;
    if (ingredientInput.trim() !== "") {
      const outcome = validateNewIngredient(ingredientInput, ingredients);
      if (outcome.kind === "error") {
        onFieldError("ingredients", outcome.message);
        ingredientInputRef.current?.focus();
        return;
      }
      if (outcome.kind === "add") {
        nextIngredients = [...ingredients, outcome.value];
      }
    }

    const trimmedNotes = notes.trim();
    if (nextIngredients.length === 0 && preferences.length === 0 && trimmedNotes === "") {
      onFieldError("ingredients", "Add an ingredient, a dietary preference or a note.");
      ingredientInputRef.current?.focus();
      return;
    }

    // Count code points like the API does, so an emoji counts as one character.
    if (Array.from(trimmedNotes).length > MAX_NOTES_LENGTH) {
      onFieldError("notes", `Use at most ${MAX_NOTES_LENGTH} characters.`);
      notesRef.current?.focus();
      return;
    }

    const servings = parseServings(servingsInput);
    if (servings === null) {
      onFieldError("servings", `Enter a whole number from ${MIN_SERVINGS} to ${MAX_SERVINGS}.`);
      servingsInputRef.current?.focus();
      return;
    }

    const accepted = onSubmit({
      ingredients: nextIngredients,
      dietary_preferences: preferences,
      notes: trimmedNotes === "" ? null : trimmedNotes,
      servings,
    });
    if (accepted && ingredientInput.trim() !== "") {
      setIngredients(nextIngredients);
      setIngredientInput("");
    }
  }

  return (
    <form className={styles.form} onSubmit={handleSubmit} noValidate>
      {formError ? (
        <FormMessage variant="error" messageRef={formErrorRef}>
          {formError}
        </FormMessage>
      ) : null}

      <IngredientListField
        inputValue={ingredientInput}
        ingredients={ingredients}
        disabled={controlsDisabled}
        canSubmitEmpty={hasInput}
        error={fieldErrors.ingredients}
        inputRef={setIngredientFieldRef}
        onInputChange={setIngredientInput}
        onIngredientsChange={setIngredients}
        onError={(message) => onFieldError("ingredients", message)}
      />

      <fieldset className={styles.fieldset} disabled={controlsDisabled}>
        <legend className={styles.legend}>Dietary preferences</legend>
        <div className={styles.checkboxGrid}>
          {DIET_OPTIONS.map((option) => {
            const checkboxId = `diet-${option.value}`;
            return (
              <label key={option.value} htmlFor={checkboxId} className={styles.checkboxLabel}>
                <input
                  id={checkboxId}
                  type="checkbox"
                  name="dietary_preferences"
                  value={option.value}
                  checked={preferences.includes(option.value)}
                  onChange={() => handleTogglePreference(option.value)}
                  className={styles.checkbox}
                />
                <span>{option.label}</span>
              </label>
            );
          })}
        </div>
        {fieldErrors.dietary_preferences ? (
          <p className={styles.fieldsetError}>{fieldErrors.dietary_preferences}</p>
        ) : null}
      </fieldset>

      <div className={styles.notesField}>
        <label htmlFor="notes-input" className={styles.notesLabel}>
          What would you like? (optional)
        </label>
        <p id="notes-hint" className={styles.notesHint}>
          Tell the AI more, such as &quot;quick, spicy, no mushrooms&quot;. Up to {MAX_NOTES_LENGTH}{" "}
          characters. For diets, also tick the boxes above, because only those are checked.
        </p>
        <textarea
          ref={(element) => {
            notesRef.current = element;
            fieldRefs.notes(element);
          }}
          id="notes-input"
          name="notes"
          rows={3}
          disabled={controlsDisabled}
          value={notes}
          onChange={(event) => {
            setNotes(event.target.value);
            onFieldError("notes", undefined);
            onFieldError("ingredients", undefined);
          }}
          aria-invalid={fieldErrors.notes ? true : undefined}
          aria-describedby={fieldErrors.notes ? "notes-error notes-hint" : "notes-hint"}
          className={
            fieldErrors.notes ? `${styles.textarea} ${styles.textareaInvalid}` : styles.textarea
          }
        />
        {fieldErrors.notes ? (
          <p id="notes-error" className={styles.fieldsetError}>
            {fieldErrors.notes}
          </p>
        ) : null}
      </div>

      <div className={styles.servingsWrap}>
        <FormField
          id="servings-input"
          name="servings"
          label="Servings"
          type="number"
          inputMode="numeric"
          min={MIN_SERVINGS}
          max={MAX_SERVINGS}
          step={1}
          value={servingsInput}
          disabled={controlsDisabled}
          onChange={(event) => {
            setServingsInput(event.target.value);
            if (fieldErrors.servings) {
              onFieldError("servings", undefined);
            }
          }}
          hint={`Between ${MIN_SERVINGS} and ${MAX_SERVINGS} servings.`}
          error={fieldErrors.servings}
          inputRef={setServingsFieldRef}
        />
      </div>

      <div className={styles.submitRow}>
        <Button
          type="submit"
          variant="primary"
          fullWidth={false}
          disabled={!hasInput || controlsDisabled}
          loading={isSubmitting}
          loadingLabel={loadingLabel}
        >
          {submitLabel}
        </Button>
      </div>

      {isSubmitting && statusMessage ? (
        <div className={styles.loadingBanner} role="status" aria-live="polite">
          <span className={styles.loadingSpinner} aria-hidden="true" />
          <span>{statusMessage}</span>
        </div>
      ) : null}
    </form>
  );
}
