import { act, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter, useLocation } from "react-router";
import { describe, expect, it } from "vitest";

import { type UseListPaginationOptions, useListPagination } from "../src/hooks/useListPagination";

function renderPagination(url: string, options: Partial<UseListPaginationOptions>) {
  return renderHook(
    () => ({
      pagination: useListPagination({
        data: undefined,
        isFetching: false,
        isPlaceholderData: false,
        ...options,
      }),
      search: useLocation().search,
    }),
    {
      wrapper: ({ children }: { children: ReactNode }) => (
        <MemoryRouter initialEntries={[url]}>{children}</MemoryRouter>
      ),
    },
  );
}

const page = (number: number, items: number, total: number) => ({
  items: Array.from({ length: items }, () => ({})),
  page: number,
  page_size: 20,
  total,
});

describe("useListPagination", () => {
  it("counts the pages, and an empty list has one page", () => {
    const full = renderPagination("/recipes?page=2", { data: page(2, 20, 41) });
    expect(full.result.current.pagination).toMatchObject({ page: 2, totalPages: 3 });

    const empty = renderPagination("/recipes", { data: page(1, 0, 0) });
    expect(empty.result.current.pagination).toMatchObject({ totalPages: 1, isPastEnd: false });
  });

  it("keeps the page in the address, and leaves it out for page 1", () => {
    const { result } = renderPagination("/recipes?page=2", { data: page(2, 20, 41) });
    act(() => result.current.pagination.goToPage(1));
    expect(result.current.search).toBe("");
  });

  it("never goes past the last page", () => {
    const { result } = renderPagination("/recipes", { data: page(1, 20, 41) });
    act(() => result.current.pagination.goToPage(99));
    expect(result.current.search).toBe("?page=3");
  });

  it("ignores a click while the next page is loading", () => {
    const { result } = renderPagination("/recipes", {
      data: page(1, 20, 41),
      isFetching: true,
      isPlaceholderData: true,
    });
    act(() => result.current.pagination.goToPage(2));
    expect(result.current.search).toBe("");
  });

  it("moves back to the last page when the current page is empty", () => {
    // For example after deleting the only recipe on page 3.
    const { result } = renderPagination("/recipes?page=3", { data: page(3, 0, 40) });
    expect(result.current.search).toBe("?page=2");
  });

  it("moves back to page 1 when nothing is left", () => {
    const { result } = renderPagination("/recipes?page=2", { data: page(2, 0, 0) });
    expect(result.current.search).toBe("");
  });
});
