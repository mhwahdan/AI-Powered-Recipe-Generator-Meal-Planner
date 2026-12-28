import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  type Rating,
  type Recipe,
  deleteRating,
  rateRecipe,
  recipeDetailQueryKey,
} from "../src/api/recipes";
import { RecipeRatingForm } from "../src/components/RecipeRatingForm";
import { apiError, createSignedInClient, createWrapper } from "./helpers";

vi.mock("../src/api/recipes", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../src/api/recipes")>()),
  rateRecipe: vi.fn(),
  deleteRating: vi.fn(),
}));

const rateRecipeMock = vi.mocked(rateRecipe);
const deleteRatingMock = vi.mocked(deleteRating);
const savedRating = { stars: 4, comment: "Tasty" } as Rating;

function renderForm(rating: Rating | null = null) {
  const client = createSignedInClient();
  const detailKey = recipeDetailQueryKey("recipe-1");
  client.setQueryData(detailKey, { id: "recipe-1", rating } as Recipe);
  const onRecipeNotFound = vi.fn();
  render(
    <RecipeRatingForm recipeId="recipe-1" rating={rating} onRecipeNotFound={onRecipeNotFound} />,
    { wrapper: createWrapper(client) },
  );
  return {
    user: userEvent.setup(),
    cachedRecipe: () => client.getQueryData<Recipe>(detailKey),
    onRecipeNotFound,
  };
}

const star = (name: string) => screen.getByRole<HTMLInputElement>("radio", { name });
const saveButton = () => screen.getByRole("button", { name: "Save rating" });

beforeEach(() => {
  rateRecipeMock.mockReset();
  deleteRatingMock.mockReset();
});

describe("RecipeRatingForm", () => {
  it("asks for stars before saving", async () => {
    const { user } = renderForm();

    await user.click(saveButton());

    expect(screen.getByText("Choose a star rating from 1 to 5.")).toBeTruthy();
    expect(document.activeElement).toBe(star("1 star"));
    expect(rateRecipeMock).not.toHaveBeenCalled();
  });

  it("saves the stars and the trimmed comment", async () => {
    rateRecipeMock.mockResolvedValue(savedRating);
    const { user, cachedRecipe } = renderForm();

    await user.click(star("4 stars"));
    await user.type(screen.getByRole("textbox"), "  Tasty ");
    await user.click(saveButton());

    expect(await screen.findByText("Rating saved: 4 out of 5 stars.")).toBeTruthy();
    expect(rateRecipeMock).toHaveBeenCalledExactlyOnceWith("recipe-1", {
      stars: 4,
      comment: "Tasty",
    });
    expect(cachedRecipe()?.rating).toEqual(savedRating);
  });

  it("sends a blank comment as no comment", async () => {
    rateRecipeMock.mockResolvedValue({ stars: 2, comment: null } as Rating);
    const { user } = renderForm();

    await user.click(star("2 stars"));
    await user.type(screen.getByRole("textbox"), "   ");
    await user.click(saveButton());

    await screen.findByText("Rating saved: 2 out of 5 stars.");
    expect(rateRecipeMock).toHaveBeenCalledWith("recipe-1", { stars: 2, comment: null });
  });

  it("keeps the user's input when saving fails", async () => {
    rateRecipeMock.mockRejectedValue(apiError(503, "service_unavailable"));
    const { user } = renderForm();

    await user.click(star("5 stars"));
    await user.click(saveButton());

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toBe("Message for service_unavailable.");
    expect(star("5 stars").checked).toBe(true);
  });

  it("removes a rating", async () => {
    deleteRatingMock.mockResolvedValue(undefined);
    const { user, cachedRecipe } = renderForm(savedRating);
    expect(star("4 stars").checked).toBe(true);

    await user.click(screen.getByRole("button", { name: "Remove rating" }));

    expect(await screen.findByText("Rating removed.")).toBeTruthy();
    expect(star("4 stars").checked).toBe(false);
    expect(cachedRecipe()?.rating).toBeNull();
  });

  it("tells the page when the recipe was deleted elsewhere", async () => {
    rateRecipeMock.mockRejectedValue(apiError(404, "not_found"));
    const { user, cachedRecipe, onRecipeNotFound } = renderForm();

    await user.click(star("3 stars"));
    await user.click(saveButton());

    await vi.waitFor(() => expect(onRecipeNotFound).toHaveBeenCalledTimes(1));
    expect(cachedRecipe()).toBeUndefined();
  });
});
