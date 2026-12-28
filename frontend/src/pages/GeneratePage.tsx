import { useMutation } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import { getGenerationErrorMessage, isAbortError } from "../api/errors";
import { type Inspiration, type RecipeContent, generateRecipes } from "../api/recipes";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { FormMessage } from "../components/FormMessage";
import { GeneratedRecipeCard } from "../components/GeneratedRecipeCard";
import { RecipeCriteriaForm } from "../components/RecipeCriteriaForm";
import { RecipeInspiration } from "../components/RecipeInspiration";
import { useDraftState } from "../hooks/useDraftState";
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
  inspiredBy: Inspiration[];
  criteria: RecipeCriteriaValues;
}

type GenerationAction = "generate" | "regenerate";

interface GenerateVariables {
  action: GenerationAction;
  criteria: RecipeCriteriaValues;
  body: Parameters<typeof generateRecipes>[0];
  signal: AbortSignal;
}

function snapshotCriteria(values: RecipeCriteriaValues): RecipeCriteriaValues {
  return {
    ingredients: [...values.ingredients],
    dietary_preferences: [...values.dietary_preferences],
    notes: values.notes,
    servings: values.servings,
  };
}

export function GeneratePage() {
  const [results, setResults] = useDraftState<GenerationResults | null>("generate.results", null);
  const [activeAction, setActiveAction] = useState<GenerationAction | null>(null);
  const [regenerateError, setRegenerateError] = useState<string | null>(null);
  const [regenerateErrorFocusCount, setRegenerateErrorFocusCount] = useState(0);
  const [announcement, setAnnouncement] = useState("");
  const [resultsFocusCount, setResultsFocusCount] = useState(0);

  const mountedRef = useRef(true);
  const abortControllerRef = useRef<AbortController | null>(null);
  const resultsHeadingRef = useRef<HTMLHeadingElement>(null);
  const regenerateErrorRef = useRef<HTMLDivElement>(null);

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

  useEffect(() => {
    if (regenerateErrorFocusCount > 0) {
      regenerateErrorRef.current?.focus();
    }
  }, [regenerateErrorFocusCount]);

  const generateMutation = useMutation({
    mutationFn: ({ body, signal }: GenerateVariables) => generateRecipes(body, signal),
    onSuccess(data, variables) {
      abortControllerRef.current = null;
      finishSubmit();
      if (!mountedRef.current) {
        return;
      }
      setActiveAction(null);
      setRegenerateError(null);
      setResults({
        batchId: Date.now(),
        recipes: data.recipes,
        inspiredBy: data.inspired_by,
        criteria: variables.criteria,
      });
      const count = data.recipes.length;
      setAnnouncement(count === 1 ? "1 recipe ready." : `${count} recipes ready.`);
      setResultsFocusCount((value) => value + 1);
    },
    onError(error, variables) {
      abortControllerRef.current = null;
      if (!mountedRef.current || isAbortError(error)) {
        finishSubmit();
        return;
      }
      setActiveAction(null);
      const message = getGenerationErrorMessage(error);
      if (variables.action === "regenerate") {
        finishSubmit();
        setRegenerateError(message);
        setRegenerateErrorFocusCount((value) => value + 1);
        return;
      }
      handleError(error, RECIPE_CRITERIA_FIELDS, message);
    },
  });

  const isGenerating = generateMutation.isPending;
  const isSubmittingForm = isGenerating && activeAction === "generate";
  const isRegenerating = isGenerating && activeAction === "regenerate";

  function handleGenerate(values: RecipeCriteriaValues): boolean {
    if (!beginSubmit(isGenerating)) {
      return false;
    }
    const criteria = snapshotCriteria(values);
    setRegenerateError(null);
    setActiveAction("generate");
    abortControllerRef.current?.abort();
    const controller = new AbortController();
    abortControllerRef.current = controller;

    generateMutation.mutate({
      action: "generate",
      criteria,
      body: {
        ...criteria,
        count: DEFAULT_RECIPE_COUNT,
        fresh: false,
      },
      signal: controller.signal,
    });
    return true;
  }

  function handleGenerateAgain(): void {
    if (!results || !beginSubmit(isGenerating)) {
      return;
    }
    const criteria = snapshotCriteria(results.criteria);
    setRegenerateError(null);
    setActiveAction("regenerate");
    abortControllerRef.current?.abort();
    const controller = new AbortController();
    abortControllerRef.current = controller;

    generateMutation.mutate({
      action: "regenerate",
      criteria,
      body: {
        ...criteria,
        count: DEFAULT_RECIPE_COUNT,
        fresh: true,
      },
      signal: controller.signal,
    });
  }

  return (
    <div className={styles.page}>
      <Card title="Generate recipes">
        <p className={styles.intro}>
          Tell us what&apos;s in your kitchen, what you can&apos;t eat, or what you&apos;re in the
          mood for. Any one of them is enough.
        </p>

        <RecipeCriteriaForm
          draftName="generate"
          submitLabel="Generate recipes"
          loadingLabel="Generating..."
          isSubmitting={isSubmittingForm}
          disabled={isRegenerating}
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
          <RecipeInspiration inspiredBy={results.inspiredBy} headingLevel="h3" />
          <div className={styles.resultsList}>
            {results.recipes.map((recipe, index) => (
              <GeneratedRecipeCard
                key={`${results.batchId}-${index}`}
                recipe={recipe}
                draftName={`generate.saved.${results.batchId}.${index}`}
                inspiredBy={results.inspiredBy}
              />
            ))}
          </div>
          {regenerateError ? (
            <FormMessage variant="error" messageRef={regenerateErrorRef}>
              {regenerateError}
            </FormMessage>
          ) : null}
          <div className={styles.regenerateRow}>
            <Button
              type="button"
              variant="secondary"
              fullWidth={false}
              ariaDisabled={isGenerating}
              loading={isRegenerating}
              loadingLabel="Generating again..."
              onClick={handleGenerateAgain}
            >
              Generate again
            </Button>
            {isRegenerating ? (
              <p className={styles.regenerateStatus} role="status" aria-live="polite">
                Generating new recipes... This can take up to a minute.
              </p>
            ) : null}
          </div>
        </section>
      ) : null}
    </div>
  );
}
