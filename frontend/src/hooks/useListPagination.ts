import { useEffect, useRef } from "react";
import { useSearchParams } from "react-router";

import { parsePageParam } from "../recipes/format";

export interface PagedSummary {
  items: readonly unknown[];
  page: number;
  page_size: number;
  total: number;
}

export interface UseListPaginationOptions {
  data: PagedSummary | undefined;
  isFetching: boolean;
  isPlaceholderData: boolean;
}

export function useListPagination({
  data,
  isFetching,
  isPlaceholderData,
}: UseListPaginationOptions) {
  const [searchParams, setSearchParams] = useSearchParams();
  const page = parsePageParam(searchParams.get("page"));

  const headingRef = useRef<HTMLHeadingElement>(null);
  const lastLoadedPageRef = useRef<number | null>(null);
  const pendingPageRef = useRef<number | null>(null);

  const isPastEnd = Boolean(!isPlaceholderData && data && data.items.length === 0 && page > 1);
  const isPageLoading = isFetching && isPlaceholderData;

  useEffect(() => {
    if (!isPlaceholderData && (!isFetching || data?.page === page)) {
      pendingPageRef.current = null;
    }
  }, [isPlaceholderData, isFetching, data?.page, page]);

  useEffect(() => {
    if (!data || isPlaceholderData || isPastEnd) {
      return;
    }
    if (lastLoadedPageRef.current !== null && lastLoadedPageRef.current !== data.page) {
      headingRef.current?.focus();
    }
    lastLoadedPageRef.current = data.page;
  }, [data, isPlaceholderData, isPastEnd]);

  useEffect(() => {
    if (!data || isPlaceholderData || data.items.length > 0 || page <= 1) {
      return;
    }
    if (data.total > 0) {
      const lastPage = Math.max(1, Math.ceil(data.total / data.page_size));
      if (lastPage !== page) {
        setSearchParams(lastPage === 1 ? {} : { page: String(lastPage) }, { replace: true });
      }
    } else {
      setSearchParams({}, { replace: true });
    }
  }, [data, isPlaceholderData, page, setSearchParams]);

  const displayedPage = data ? data.page : page;
  const totalPages = data ? Math.max(1, Math.ceil(data.total / data.page_size)) : 1;

  function goToPage(targetPage: number): void {
    if (isPageLoading || pendingPageRef.current !== null) {
      return;
    }
    const clampedPage = Math.min(totalPages, Math.max(1, targetPage));
    if (clampedPage === displayedPage || clampedPage === page) {
      return;
    }
    pendingPageRef.current = clampedPage;
    if (clampedPage <= 1) {
      setSearchParams({});
    } else {
      setSearchParams({ page: String(clampedPage) });
    }
  }

  return {
    page,
    displayedPage,
    totalPages,
    isPastEnd,
    isPageLoading,
    headingRef,
    goToPage,
  };
}
