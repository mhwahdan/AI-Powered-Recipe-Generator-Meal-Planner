import type { Inspiration } from "../api/recipes";
import styles from "./RecipeInspiration.module.css";

const THEMEALDB_HOST = "www.themealdb.com";
const THEMEALDB_HOME_URL = "https://www.themealdb.com/";

function isSafeThemealdbUrl(raw: string): boolean {
  if (!raw || raw.includes("\\") || /\s/.test(raw)) {
    return false;
  }
  for (let i = 0; i < raw.length; i += 1) {
    const code = raw.charCodeAt(i);
    if (code < 0x20 || code === 0x7f) {
      return false;
    }
  }
  try {
    const parsed = new URL(raw);
    return (
      parsed.protocol === "https:" &&
      parsed.hostname === THEMEALDB_HOST &&
      parsed.username === "" &&
      parsed.password === "" &&
      parsed.port === ""
    );
  } catch {
    return false;
  }
}

export interface RecipeInspirationProps {
  inspiredBy: readonly Inspiration[];
  headingLevel?: "h2" | "h3" | "h4";
}

export function RecipeInspiration({ inspiredBy, headingLevel = "h2" }: RecipeInspirationProps) {
  const safeItems = inspiredBy.filter((item) => isSafeThemealdbUrl(item.url));
  if (safeItems.length === 0) {
    return null;
  }

  const Heading = headingLevel;

  return (
    <section className={styles.inspiration} aria-label="Inspired by">
      <Heading className={styles.heading}>Inspired by</Heading>
      <ul className={styles.list}>
        {safeItems.map((item, index) => (
          <li key={`${item.source_id}-${index}`} className={styles.item}>
            <a href={item.url} target="_blank" rel="noopener noreferrer" className={styles.link}>
              {item.title}
              <span className={styles.srOnly}> (opens in a new tab)</span>
            </a>
          </li>
        ))}
      </ul>
      <p className={styles.attribution}>
        Recipe data:{" "}
        <a
          href={THEMEALDB_HOME_URL}
          target="_blank"
          rel="noopener noreferrer"
          className={styles.link}
        >
          TheMealDB
          <span className={styles.srOnly}> (opens in a new tab)</span>
        </a>
      </p>
    </section>
  );
}
