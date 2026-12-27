import { Button } from "./Button";
import styles from "./PaginationNav.module.css";

export interface PaginationNavProps {
  ariaLabel?: string;
  page: number;
  totalPages: number;
  isLoading: boolean;
  onPageChange: (nextPage: number) => void;
}

export function PaginationNav({
  ariaLabel = "Pagination",
  page,
  totalPages,
  isLoading,
  onPageChange,
}: PaginationNavProps) {
  return (
    <nav aria-label={ariaLabel} className={styles.pagination}>
      <Button
        type="button"
        variant="secondary"
        fullWidth={false}
        disabled={page <= 1}
        ariaDisabled={isLoading}
        onClick={() => onPageChange(page - 1)}
      >
        Previous
      </Button>
      <span className={styles.pageInfo}>
        Page {page} of {totalPages}
      </span>
      <Button
        type="button"
        variant="secondary"
        fullWidth={false}
        disabled={page >= totalPages}
        ariaDisabled={isLoading}
        onClick={() => onPageChange(page + 1)}
      >
        Next
      </Button>
    </nav>
  );
}
