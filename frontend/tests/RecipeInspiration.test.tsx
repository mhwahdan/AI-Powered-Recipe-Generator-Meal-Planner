import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { Inspiration } from "../src/api/recipes";
import { RecipeInspiration } from "../src/components/RecipeInspiration";

const item = (url: string, title = "Koshari") => ({ source_id: "1", title, url }) as Inspiration;

describe("RecipeInspiration", () => {
  it("links to the TheMealDB recipe", () => {
    render(<RecipeInspiration inspiredBy={[item("https://www.themealdb.com/meal/1")]} />);
    const link = screen.getByRole("link", { name: /Koshari/ });
    expect(link.getAttribute("href")).toBe("https://www.themealdb.com/meal/1");
    expect(link.getAttribute("rel")).toContain("noopener");
  });

  it.each([
    "javascript:alert(1)",
    "http://www.themealdb.com/meal/1",
    "https://www.themealdb.com.evil.example/meal/1",
    "https://user:pass@www.themealdb.com/meal/1",
    "https://www.themealdb.com:8443/meal/1",
    "https://www.themealdb.com\\@evil.example/",
    "not a url",
    "",
  ])("shows nothing for the unsafe link %j", (url) => {
    const { container } = render(<RecipeInspiration inspiredBy={[item(url)]} />);
    expect(container.childElementCount).toBe(0);
  });

  it("drops only the unsafe links from a list", () => {
    render(
      <RecipeInspiration
        inspiredBy={[
          item("https://www.themealdb.com/meal/1", "Safe dish"),
          item("https://evil.example/", "Unsafe dish"),
        ]}
      />,
    );
    expect(screen.getByRole("link", { name: /^Safe dish/ })).toBeTruthy();
    expect(screen.queryByText(/Unsafe dish/)).toBeNull();
  });
});
