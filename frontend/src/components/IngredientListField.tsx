import { type KeyboardEvent, useEffect, useMemo, useRef, useState } from "react";

import { MAX_INGREDIENTS, MAX_INGREDIENT_LENGTH, validateNewIngredient } from "../recipes/format";
import { Button } from "./Button";
import { FormField } from "./FormField";
import styles from "./IngredientListField.module.css";

export interface IngredientListFieldProps {
  inputValue: string;
  ingredients: readonly string[];
  disabled: boolean;
  canSubmitEmpty: boolean;
  error?: string;
  inputRef: (element: HTMLElement | null) => void;
  onInputChange: (value: string) => void;
  onIngredientsChange: (next: string[]) => void;
  onError: (message: string | undefined) => void;
}

export function IngredientListField({
  inputValue,
  ingredients,
  disabled,
  canSubmitEmpty,
  error,
  inputRef,
  onInputChange,
  onIngredientsChange,
  onError,
}: IngredientListFieldProps) {
  const [removeFocusState, setRemoveFocusState] = useState<{ count: number; index: number }>({
    count: 0,
    index: -1,
  });

  const localInputRef = useRef<HTMLInputElement>(null);
  const removeButtonRefs = useRef<(HTMLButtonElement | null)[]>([]);

  useEffect(() => {
    if (removeFocusState.count === 0) {
      return;
    }
    removeButtonRefs.current.length = ingredients.length;
    const targetButton =
      removeButtonRefs.current[removeFocusState.index] ??
      removeButtonRefs.current[removeFocusState.index - 1];
    if (targetButton) {
      targetButton.focus();
    } else {
      localInputRef.current?.focus();
    }
  }, [removeFocusState, ingredients.length]);

  const setFieldRef = useMemo(
    () => (element: HTMLInputElement | null) => {
      localInputRef.current = element;
      inputRef(element);
    },
    [inputRef],
  );

  function handleAdd() {
    if (disabled) {
      return;
    }
    const outcome = validateNewIngredient(inputValue, ingredients);
    if (outcome.kind === "empty") {
      return;
    }
    if (outcome.kind === "duplicate") {
      onInputChange("");
      onError(undefined);
      localInputRef.current?.focus();
      return;
    }
    if (outcome.kind === "error") {
      onError(outcome.message);
      localInputRef.current?.focus();
      return;
    }
    onIngredientsChange([...ingredients, outcome.value]);
    onInputChange("");
    onError(undefined);
    localInputRef.current?.focus();
  }

  function handleKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    if (event.key !== "Enter") {
      return;
    }
    if (disabled) {
      event.preventDefault();
      return;
    }
    if (inputValue.trim() !== "") {
      event.preventDefault();
      handleAdd();
    } else if (!canSubmitEmpty) {
      event.preventDefault();
    }
  }

  function handleRemove(indexToRemove: number) {
    if (disabled) {
      return;
    }
    onIngredientsChange(ingredients.filter((_, index) => index !== indexToRemove));
    onError(undefined);
    setRemoveFocusState((prev) => ({ count: prev.count + 1, index: indexToRemove }));
  }

  return (
    <div className={styles.ingredientSection}>
      <div className={styles.ingredientRow}>
        <div className={styles.ingredientInputWrap}>
          <FormField
            id="ingredient-input"
            name="ingredients"
            label="Ingredients"
            type="text"
            autoComplete="off"
            value={inputValue}
            disabled={disabled}
            onChange={(event) => {
              onInputChange(event.target.value);
              if (error) {
                onError(undefined);
              }
            }}
            onKeyDown={handleKeyDown}
            hint={`Press Enter or click Add. Up to ${MAX_INGREDIENTS} ingredients (${MAX_INGREDIENT_LENGTH} characters each).`}
            error={error}
            inputRef={setFieldRef}
          />
        </div>
        <div className={styles.addButtonWrap}>
          <Button
            type="button"
            variant="secondary"
            fullWidth={false}
            disabled={disabled || inputValue.trim() === ""}
            onClick={handleAdd}
          >
            Add
          </Button>
        </div>
      </div>

      {ingredients.length > 0 ? (
        <ul className={styles.chipList} aria-label="Added ingredients">
          {ingredients.map((item, index) => (
            <li key={item.toLowerCase()} className={styles.chip}>
              <span className={styles.chipText}>{item}</span>
              <button
                ref={(element) => {
                  removeButtonRefs.current[index] = element;
                }}
                type="button"
                className={styles.chipRemove}
                aria-label={`Remove ${item}`}
                disabled={disabled}
                onClick={() => handleRemove(index)}
              >
                <span aria-hidden="true">×</span>
              </button>
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}
