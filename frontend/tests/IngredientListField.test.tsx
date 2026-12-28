import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it } from "vitest";

import { IngredientListField } from "../src/components/IngredientListField";
import { MAX_INGREDIENT_LENGTH } from "../src/recipes/format";

const ignoreRef = () => {};

function Field({ initial = [] }: { initial?: string[] }) {
  const [value, setValue] = useState("");
  const [ingredients, setIngredients] = useState(initial);
  const [error, setError] = useState<string>();
  return (
    <IngredientListField
      inputValue={value}
      ingredients={ingredients}
      disabled={false}
      canSubmitEmpty={false}
      error={error}
      inputRef={ignoreRef}
      onInputChange={setValue}
      onIngredientsChange={setIngredients}
      onError={setError}
    />
  );
}

const input = () => screen.getByRole<HTMLInputElement>("textbox", { name: "Ingredients" });
const items = () => screen.queryAllByRole("listitem").map((item) => item.firstChild?.textContent);

describe("IngredientListField", () => {
  it("adds an ingredient with Enter or the button, and keeps the focus in the box", async () => {
    const user = userEvent.setup();
    render(<Field />);

    await user.type(input(), "rice{Enter}");
    await user.type(input(), " tomato ");
    await user.click(screen.getByRole("button", { name: "Add" }));

    expect(items()).toEqual(["rice", "tomato"]);
    expect(input().value).toBe("");
    expect(document.activeElement).toBe(input());
  });

  it("clears a duplicate without adding it", async () => {
    const user = userEvent.setup();
    render(<Field initial={["Rice"]} />);

    await user.type(input(), "rice{Enter}");

    expect(items()).toEqual(["Rice"]);
    expect(input().value).toBe("");
  });

  it("explains a name that is too long, until the user edits it", async () => {
    const user = userEvent.setup();
    render(<Field />);

    await user.type(input(), `${"a".repeat(MAX_INGREDIENT_LENGTH + 1)}{Enter}`);
    expect(screen.getByText(/Use at most 60 characters/)).toBeTruthy();
    expect(input().getAttribute("aria-invalid")).toBe("true");
    expect(items()).toEqual([]);

    await user.type(input(), "{Backspace}");
    expect(screen.queryByText(/Use at most 60 characters/)).toBeNull();
  });

  it("moves the focus to a neighbour after a removal, and to the box after the last", async () => {
    const user = userEvent.setup();
    render(<Field initial={["rice", "tomato"]} />);

    await user.click(screen.getByRole("button", { name: "Remove tomato" }));
    const removeRice = screen.getByRole("button", { name: "Remove rice" });
    expect(document.activeElement).toBe(removeRice);

    await user.click(removeRice);
    expect(items()).toEqual([]);
    expect(document.activeElement).toBe(input());
  });
});
