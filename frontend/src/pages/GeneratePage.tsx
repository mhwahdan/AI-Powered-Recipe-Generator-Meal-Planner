import { useMutation } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import { getGenerationErrorMessage, isAbortError } from "../api/errors";
import { type RecipeContent, generateRecipes } from "../api/recipes";
import { Card } from "../components/Card";
import { GeneratedRecipeCard } from "../components/GeneratedRecipeCard";
import { RecipeCriteriaForm } from "../components/RecipeCriteriaForm";
import { useFormErrors } from "../hooks/useFormErrors";
import {
  DEFAULT_RECIPE_COUNT,
  RECIPE_CRITERIA_FIELDS,
  type RecipeCriteriaValues,
} from "../recipes/format";
import styles from "./GeneratePage.module.css";

interface GenerationResults {
  batchId: number;
  recipes: RecipeContent[];
}

export function GeneratePage() {
  const [results, setResults] = useState<GenerationResults | null>(null);
  const [announcement, setAnnouncement] = useState("");
  const [resultsFocusCount, setResultsFocusCount] = useState(0);

  const mountedRef = useRef(true);
  const abortControllerRef = useRef<AbortController | null>(null);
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
  } = useFormErrors(RECIPE_CRITERIA_FIELDS);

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
      handleError(error, RECIPE_CRITERIA_FIELDS, getGenerationErrorMessage(error));
    },
  });

  const isGenerating = generateMutation.isPending;

  function handleGenerate(values: RecipeCriteriaValues): boolean {
    if (!beginSubmit(isGenerating)) {
      return false;
    }
    abortControllerRef.current?.abort();
    const controller = new AbortController();
    abortControllerRef.current = controller;

    generateMutation.mutate({
      body: {
        ...values,
        count: DEFAULT_RECIPE_COUNT,
      },
      signal: controller.signal,
    });
    return true;
  }

  return (
    <div className={styles.page}>
      <Card title="Generate recipes">
        <p className={styles.intro}>
          Add the ingredients you have or pick dietary preferences to get recipe ideas.
        </p>

        <RecipeCriteriaForm
          submitLabel="Generate recipes"
          loadingLabel="Generating..."
          isSubmitting={isGenerating}
          statusMessage="Generating recipes... This can take up to a minute."
          formError={formError}
          fieldErrors={fieldErrors}
          fieldRefs={fieldRefs}
          formErrorRef={formErrorRef}
          onFieldError={setFieldError}
          onSubmit={handleGenerate}
        />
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
