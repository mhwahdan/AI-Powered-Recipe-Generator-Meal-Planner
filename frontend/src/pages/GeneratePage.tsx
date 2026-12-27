import { useMutation, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, type KeyboardEvent, useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router";

import { getBootstrapUser } from "../api/bootstrap";
import { getErrorMessage, getGenerationErrorMessage, isAbortError } from "../api/errors";
import {
  type Diet,
  type RecipeContent,
  generateRecipes,
  recipeDetailQueryKey,
  recipesListKeyPrefix,
  saveRecipe,
} from "../api/recipes";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { FormField } from "../components/FormField";
import { FormMessage } from "../components/FormMessage";
import { RecipeDetails } from "../components/RecipeDetails";
import { useFormErrors } from "../hooks/useFormErrors";
import {
  DEFAULT_RECIPE_COUNT,
  DEFAULT_SERVINGS,
  DIET_OPTIONS,
  MAX_INGREDIENTS,
  MAX_INGREDIENT_LENGTH,
  MAX_SERVINGS,
  MIN_SERVINGS,
} from "../recipes/format";
import styles from "./GeneratePage.module.css";

const GENERATE_FIELDS = ["ingredients", "dietary_preferences", "servings"] as const;

interface GenerationResults {
  batchId: number;
  recipes: RecipeContent[];
}

interface GeneratedRecipeCardProps {
  recipe: RecipeContent;
}

function GeneratedRecipeCard({ recipe }: GeneratedRecipeCardProps) {
  const queryClient = useQueryClient();
  const [savedId, setSavedId] = useState<string | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [saveFocusCount, setSaveFocusCount] = useState(0);
  const [errorFocusCount, setErrorFocusCount] = useState(0);

  const mountedRef = useRef(true);
  const savingRef = useRef(false);
  const viewLinkRef = useRef<HTMLAnchorElement>(null);
  const saveErrorRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      savingRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (saveFocusCount > 0) {
      viewLinkRef.current?.focus();
    }
  }, [saveFocusCount]);

  useEffect(() => {
    if (errorFocusCount > 0) {
      saveErrorRef.current?.focus();
    }
  }, [errorFocusCount]);

  const saveMutation = useMutation({
    mutationFn: saveRecipe,
    onSuccess(saved) {
      if (getBootstrapUser(queryClient) === null) {
        savingRef.current = false;
        return;
      }
      queryClient.setQueryData(recipeDetailQueryKey(saved.id), saved);
      void queryClient.invalidateQueries({ queryKey: recipesListKeyPrefix });
      if (!mountedRef.current) {
        return;
      }
      savingRef.current = false;
      setSavedId(saved.id);
      setSaveError(null);
      setSaveFocusCount((count) => count + 1);
    },
    onError(error) {
      savingRef.current = false;
      if (!mountedRef.current || isAbortError(error)) {
        return;
      }
      setSaveError(getErrorMessage(error));
      setErrorFocusCount((count) => count + 1);
    },
  });

  function handleSave() {
    if (savingRef.current || saveMutation.isPending || savedId !== null) {
      return;
    }
    savingRef.current = true;
    setSaveError(null);
    saveMutation.mutate(recipe);
  }

  return (
    <article className={styles.recipeCard}>
      <h3 className={styles.recipeTitle}>{recipe.title}</h3>
      <RecipeDetails recipe={recipe} headingLevel="h4" />

      {saveError ? (
        <FormMessage variant="error" messageRef={saveErrorRef}>
          {saveError}
        </FormMessage>
      ) : null}

      <div className={styles.recipeActions}>
        {savedId ? (
          <Link ref={viewLinkRef} to={`/recipes/${savedId}`} className={styles.savedLink}>
            View saved recipe
          </Link>
        ) : (
          <Button
            type="button"
            variant="primary"
            fullWidth={false}
            disabled={saveMutation.isPending}
            loading={saveMutation.isPending}
            loadingLabel="Saving..."
            onClick={handleSave}
          >
            Save
          </Button>
        )}
      </div>
    </article>
  );
}

function validateNewIngredient(
  rawValue: string,
  existing: readonly string[],
):
  | { kind: "empty" }
  | { kind: "duplicate" }
  | { kind: "error"; message: string }
  | { kind: "add"; value: string } {
  const trimmed = rawValue.trim();
  if (trimmed === "") {
    return { kind: "empty" };
  }
  if (trimmed.length > MAX_INGREDIENT_LENGTH) {
    return {
      kind: "error",
      message: `Use at most ${MAX_INGREDIENT_LENGTH} characters per ingredient.`,
    };
  }
  const lower = trimmed.toLowerCase();
  if (existing.some((item) => item.toLowerCase() === lower)) {
    return { kind: "duplicate" };
  }
  if (existing.length >= MAX_INGREDIENTS) {
    return {
      kind: "error",
      message: `You can add at most ${MAX_INGREDIENTS} ingredients.`,
    };
  }
  return { kind: "add", value: trimmed };
}

function parseServings(raw: string): number | null {
  const trimmed = raw.trim();
  if (!/^[1-9]\d*$/.test(trimmed)) {
    return null;
  }
  const value = Number.parseInt(trimmed, 10);
  if (value < MIN_SERVINGS || value > MAX_SERVINGS) {
    return null;
  }
  return value;
}

export function GeneratePage() {
  const [ingredientInput, setIngredientInput] = useState("");
  const [ingredients, setIngredients] = useState<string[]>([]);
  const [preferences, setPreferences] = useState<Diet[]>([]);
  const [servingsInput, setServingsInput] = useState(String(DEFAULT_SERVINGS));
  const [results, setResults] = useState<GenerationResults | null>(null);
  const [announcement, setAnnouncement] = useState("");

  const [resultsFocusCount, setResultsFocusCount] = useState(0);
  const [removeFocusState, setRemoveFocusState] = useState<{ count: number; index: number }>({
    count: 0,
    index: -1,
  });

  const mountedRef = useRef(true);
  const abortControllerRef = useRef<AbortController | null>(null);
  const ingredientInputRef = useRef<HTMLInputElement>(null);
  const servingsInputRef = useRef<HTMLInputElement>(null);
  const removeButtonRefs = useRef<(HTMLButtonElement | null)[]>([]);
  const resultsHeadingRef = useRef<HTMLHeadingElement>(null);
  const batchCounterRef = useRef(0);

  const {
    fieldErrors,
    formError,
    fieldRefs,
    formErrorRef,
    beginSubmit,
    finishSubmit,
    setFieldError,
    handleError,
  } = useFormErrors(GENERATE_FIELDS);

  useEffect(() => {
    document.title = "Generate recipes - Meal Planner";
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      abortControllerRef.current?.abort();
      abortControllerRef.current = null;
    };
  }, []);

  useEffect(() => {
    if (resultsFocusCount > 0) {
      resultsHeadingRef.current?.focus();
    }
  }, [resultsFocusCount]);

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
      ingredientInputRef.current?.focus();
    }
  }, [removeFocusState, ingredients.length]);

  const setIngredientFieldRef = useMemo(
    () => (element: HTMLInputElement | null) => {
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

  const generateMutation = useMutation({
    mutationFn: ({
      body,
      signal,
    }: {
      body: Parameters<typeof generateRecipes>[0];
      signal: AbortSignal;
    }) => generateRecipes(body, signal),
    onSuccess(data) {
      abortControllerRef.current = null;
      finishSubmit();
      if (!mountedRef.current) {
        return;
      }
      batchCounterRef.current += 1;
      setResults({ batchId: batchCounterRef.current, recipes: data.recipes });
      const count = data.recipes.length;
      setAnnouncement(count === 1 ? "1 recipe ready." : `${count} recipes ready.`);
      setResultsFocusCount((value) => value + 1);
    },
    onError(error) {
      abortControllerRef.current = null;
      if (!mountedRef.current || isAbortError(error)) {
        finishSubmit();
        return;
      }
      handleError(error, GENERATE_FIELDS, getGenerationErrorMessage(error));
    },
  });

  const isGenerating = generateMutation.isPending;
  const hasInput =
    ingredients.length > 0 || ingredientInput.trim().length > 0 || preferences.length > 0;

  function handleAddIngredient() {
    if (isGenerating) {
      return;
    }
    const outcome = validateNewIngredient(ingredientInput, ingredients);
    if (outcome.kind === "empty") {
      return;
    }
    if (outcome.kind === "duplicate") {
      setIngredientInput("");
      setFieldError("ingredients", undefined);
      ingredientInputRef.current?.focus();
      return;
    }
    if (outcome.kind === "error") {
      setFieldError("ingredients", outcome.message);
      ingredientInputRef.current?.focus();
      return;
    }
    setIngredients((current) => [...current, outcome.value]);
    setIngredientInput("");
    setFieldError("ingredients", undefined);
    ingredientInputRef.current?.focus();
  }

  function handleIngredientKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    if (event.key !== "Enter") {
      return;
    }
    if (isGenerating) {
      event.preventDefault();
      return;
    }
    if (ingredientInput.trim() !== "") {
      event.preventDefault();
      handleAddIngredient();
    } else if (!hasInput) {
      event.preventDefault();
    }
  }

  function handleRemoveIngredient(indexToRemove: number) {
    if (isGenerating) {
      return;
    }
    setIngredients((current) => current.filter((_, index) => index !== indexToRemove));
    setFieldError("ingredients", undefined);
    setRemoveFocusState((prev) => ({ count: prev.count + 1, index: indexToRemove }));
  }

  function handleTogglePreference(diet: Diet) {
    setPreferences((current) =>
      current.includes(diet) ? current.filter((item) => item !== diet) : [...current, diet],
    );
    setFieldError("dietary_preferences", undefined);
    setFieldError("ingredients", undefined);
  }

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!hasInput) {
      return;
    }
    if (!beginSubmit(isGenerating)) {
      return;
    }

    let nextIngredients = ingredients;
    if (ingredientInput.trim() !== "") {
      const outcome = validateNewIngredient(ingredientInput, ingredients);
      if (outcome.kind === "error") {
        finishSubmit();
        setFieldError("ingredients", outcome.message);
        ingredientInputRef.current?.focus();
        return;
      }
      if (outcome.kind === "add") {
        nextIngredients = [...ingredients, outcome.value];
        setIngredients(nextIngredients);
      }
      setIngredientInput("");
    }

    if (nextIngredients.length === 0 && preferences.length === 0) {
      finishSubmit();
      setFieldError("ingredients", "Add at least one ingredient or dietary preference.");
      ingredientInputRef.current?.focus();
      return;
    }

    const servings = parseServings(servingsInput);
    if (servings === null) {
      finishSubmit();
      setFieldError("servings", `Enter a whole number from ${MIN_SERVINGS} to ${MAX_SERVINGS}.`);
      servingsInputRef.current?.focus();
      return;
    }

    abortControllerRef.current?.abort();
    const controller = new AbortController();
    abortControllerRef.current = controller;

    generateMutation.mutate({
      body: {
        ingredients: nextIngredients,
        dietary_preferences: preferences,
        servings,
        count: DEFAULT_RECIPE_COUNT,
      },
      signal: controller.signal,
    });
  }

  return (
    <div className={styles.page}>
      <Card title="Generate recipes">
        <p className={styles.intro}>
          Add the ingredients you have or pick dietary preferences to get recipe ideas.
        </p>

        <form className={styles.form} onSubmit={handleSubmit} noValidate>
          {formError ? (
            <FormMessage variant="error" messageRef={formErrorRef}>
              {formError}
            </FormMessage>
          ) : null}

          <div className={styles.ingredientSection}>
            <div className={styles.ingredientRow}>
              <div className={styles.ingredientInputWrap}>
                <FormField
                  id="ingredient-input"
                  name="ingredients"
                  label="Ingredients"
                  type="text"
                  autoComplete="off"
                  value={ingredientInput}
                  disabled={isGenerating}
                  onChange={(event) => {
                    setIngredientInput(event.target.value);
                    if (fieldErrors.ingredients) {
                      setFieldError("ingredients", undefined);
                    }
                  }}
                  onKeyDown={handleIngredientKeyDown}
                  hint={`Press Enter or click Add. Up to ${MAX_INGREDIENTS} ingredients (${MAX_INGREDIENT_LENGTH} characters each).`}
                  error={fieldErrors.ingredients}
                  inputRef={setIngredientFieldRef}
                />
              </div>
              <div className={styles.addButtonWrap}>
                <Button
                  type="button"
                  variant="secondary"
                  fullWidth={false}
                  disabled={isGenerating || ingredientInput.trim() === ""}
                  onClick={handleAddIngredient}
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
                      disabled={isGenerating}
                      onClick={() => handleRemoveIngredient(index)}
                    >
                      <span aria-hidden="true">×</span>
                    </button>
                  </li>
                ))}
              </ul>
            ) : null}
          </div>

          <fieldset className={styles.fieldset} disabled={isGenerating}>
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
              disabled={isGenerating}
              onChange={(event) => {
                setServingsInput(event.target.value);
                if (fieldErrors.servings) {
                  setFieldError("servings", undefined);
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
              disabled={!hasInput || isGenerating}
              loading={isGenerating}
              loadingLabel="Generating..."
            >
              Generate recipes
            </Button>
          </div>

          {isGenerating ? (
            <div className={styles.loadingBanner} role="status" aria-live="polite">
              <span className={styles.loadingSpinner} aria-hidden="true" />
              <span>Generating recipes... This can take up to a minute.</span>
            </div>
          ) : null}
        </form>
      </Card>

      <p className={styles.srOnly} role="status" aria-live="polite">
        {announcement}
      </p>

      {results ? (
        <section className={styles.resultsSection} aria-labelledby="generated-recipes-heading">
          <h2
            id="generated-recipes-heading"
            ref={resultsHeadingRef}
            tabIndex={-1}
            className={styles.resultsHeading}
          >
            Generated recipes
          </h2>
          <p className={styles.allergyNote} role="note">
            These recipes are AI-generated. Always check the ingredients if you have food allergies
            or dietary restrictions.
          </p>
          <div className={styles.resultsList}>
            {results.recipes.map((recipe, index) => (
              <GeneratedRecipeCard key={`${results.batchId}-${index}`} recipe={recipe} />
            ))}
          </div>
        </section>
      ) : null}
    </div>
  );
}
