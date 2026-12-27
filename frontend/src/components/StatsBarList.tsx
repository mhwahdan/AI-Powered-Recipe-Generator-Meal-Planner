import styles from "./StatsBarList.module.css";

export interface StatsBarItem {
  label: string;
  count: number;
}

export interface StatsBarListProps {
  items: readonly StatsBarItem[];
  emptyMessage: string;
}

function formatRecipeCount(count: number): string {
  return count === 1 ? "1 recipe" : `${count} recipes`;
}

export function StatsBarList({ items, emptyMessage }: StatsBarListProps) {
  if (items.length === 0) {
    return <p className={styles.empty}>{emptyMessage}</p>;
  }

  const maxCount = Math.max(...items.map((item) => item.count), 1);

  return (
    <ol className={styles.list}>
      {items.map((item) => {
        const widthPercent = Math.max(4, Math.round((item.count / maxCount) * 100));
        return (
          <li key={item.label} className={styles.item}>
            <div className={styles.header}>
              <span className={styles.label}>{item.label}</span>
              <span className={styles.count}>{formatRecipeCount(item.count)}</span>
            </div>
            <div className={styles.track} aria-hidden="true">
              <div className={styles.fill} style={{ width: `${widthPercent}%` }} />
            </div>
          </li>
        );
      })}
    </ol>
  );
}
