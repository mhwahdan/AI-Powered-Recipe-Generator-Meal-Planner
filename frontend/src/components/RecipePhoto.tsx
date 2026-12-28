import { useState } from "react";

import type { RecipePhoto as RecipePhotoData } from "../api/recipes";
import styles from "./RecipePhoto.module.css";

export interface RecipePhotoProps {
  photo: RecipePhotoData | null | undefined;
}

export function RecipePhoto({ photo }: RecipePhotoProps) {
  const [failedUrl, setFailedUrl] = useState<string | null>(null);

  if (!photo || photo.image_url === failedUrl) {
    return (
      <div className={styles.placeholder}>
        <svg viewBox="0 0 48 48" className={styles.icon} aria-hidden="true">
          <circle cx="24" cy="24" r="12" />
          <circle cx="24" cy="24" r="7" />
          <path d="M6 10v8a3 3 0 0 0 6 0v-8M9 10v28M42 38V10c-4 2-5 8-5 14h5" />
        </svg>
        <span>No photo of a similar dish</span>
      </div>
    );
  }

  return (
    <figure className={styles.figure}>
      <img
        src={photo.image_url}
        alt={`Similar dish: ${photo.title}`}
        loading="lazy"
        referrerPolicy="no-referrer"
        className={styles.image}
        onError={() => setFailedUrl(photo.image_url)}
      />
      <figcaption className={styles.caption}>
        Similar dish, not this exact recipe:{" "}
        <a href={photo.url} target="_blank" rel="noopener noreferrer">
          {photo.title}
        </a>{" "}
        (photo: TheMealDB)
      </figcaption>
    </figure>
  );
}
