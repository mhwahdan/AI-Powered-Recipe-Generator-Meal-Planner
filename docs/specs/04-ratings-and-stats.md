# 04: Ratings and stats

**Status:** Approved
**Depends on:** `02-recipes.md`, `03-meal-plans.md`
**Tasks:** `docs/tasks/step-4.md`
**Core API operations:** `rateRecipe`, `deleteRating`, `getStats`
**BFF operations:** `bffRateRecipe`, `bffDeleteRating`, `bffGetStats`

## User stories

- As a user, I rate a saved recipe and note what I thought, so that I remember which ones were good.
- As a user, I see totals about what I've saved.

## Requirements: ratings

- **RATE-01** `PUT /api/recipes/{recipe_id}/rating` adds or replaces the rating of one of the user's saved recipes: 1 to 5 stars, and an optional comment of up to 1000 characters. An empty comment is stored as null. REC-14 applies to the comment.
- **RATE-02** `DELETE` on the same address removes the rating and returns `204`, also when there was none.
- **RATE-03** A recipe's `rating` now holds its rating, or null, wherever recipes are returned. Listing a page still takes a fixed number of queries.
- **RATE-04** Deleting a recipe deletes its rating.
- **RATE-05** The recipe page shows the rating, with a form to add, change or remove it. The stars can be chosen with the keyboard, and each has a text label. The saved list shows the stars.

## Requirements: stats

- **STAT-01** `GET /api/stats` returns these figures for the signed-in user, calculated in the database:

| Field | Meaning |
|---|---|
| `total_recipes`, `total_meal_plans` | Number saved now |
| `recipes_last_7_days` | Recipes saved in the last 168 hours |
| `top_ingredients` | The 5 ingredients in the most recipes. Names are compared in lowercase, and each recipe counts once. Ties are in alphabetical order |
| `by_diet` | Number of recipes for each dietary tag that is used, highest first, then alphabetical |
| `average_rating` | Average stars, rounded to one decimal place, or null without ratings |
| `highest_rated` | Up to 5 rated recipes, most stars first, then the most recently rated |

- **STAT-02** `/stats` shows the figures, with simple bars made with CSS for ingredients and diets. The highest-rated recipes link to their pages. With nothing saved, it links to the Generate page. No chart library is added.
- **STAT-03** The header gets the link **Stats**.
- **STAT-04** The three BFF operations pass through to the core API, as in REC-16.

## Data

One migration adds the table `ratings`: `recipe_id` (primary key, deleted with the recipe), `stars` (1 to 5), `comment` (null allowed), `updated_at`. The owner is the recipe's owner.

## Acceptance criteria

- **AC-RATE-01** `[test]` Given a saved recipe, when I rate it twice, then only the second rating remains, and it appears in the recipe and in the list. (RATE-01, 03)
- **AC-RATE-02** `[test]` Given 0 or 6 stars, or a comment of 1001 characters, when I rate, then I get `422`. (RATE-01)
- **AC-RATE-03** `[test]` Given another user's recipe, when I rate it or remove its rating, then I get `404` and nothing changes. (GEN-02)
- **AC-RATE-04** `[test]` Given a rated recipe, when I remove the rating twice, then both return `204`. When I delete a rated recipe, its rating is gone. (RATE-02, 04)
- **AC-STAT-01** `[test]` Given a new user, then all totals are 0, the lists are empty and `average_rating` is null. (STAT-01)
- **AC-STAT-02** `[test]` Given known recipes, plans and ratings of two users, then every figure is correct for each of them, including ties, "Tomato" and "tomato", and a recipe saved 8 days ago. (STAT-01)
- **AC-STAT-03** `[e2e]` Given a saved recipe, when I give it 4 stars with a comment, then the Stats page shows an average of 4 and links to the recipe. (RATE-05, STAT-02, 03)
