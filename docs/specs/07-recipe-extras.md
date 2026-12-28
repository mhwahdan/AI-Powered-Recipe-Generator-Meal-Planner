# 07: Wishes, calories, photos and switching pages

**Status:** Requested by the owner on 28 December 2026, after the final review. Built from that request, and reviewed with its pull request.
**Depends on:** `02-recipes.md`, `03-meal-plans.md`, `06-recipe-search.md`
**Tasks:** `docs/tasks/step-7.md`

## User stories

- As a user, I can write what I feel like eating in my own words, so that Gemini knows more than my ingredients and diets.
- As a user, I see about how many calories a serving has, and what a planned day adds up to.
- As a user, I see a photo of a similar dish, so that I can picture the recipe.
- As a user, I can visit another page and come back without losing what I entered or generated.

## Requirements: wishes in your own words

- **NOTE-01** The recipe form and the meal plan form have an optional text box of up to 500 characters. The field is `notes` in `GenerateRecipesRequest` and `GenerateMealPlanRequest`. Blank text counts as no note.
- **NOTE-02** A request needs an ingredient, a dietary preference or a note. A note alone is enough.
- **NOTE-03** The note goes to Gemini as data, separate from our instructions. The prompt says that it describes wishes only and can't override the diets, the servings or the rules. REC-03 and REC-04 still check every answer.
- **NOTE-04** The note is part of the cache key (SAVE-01), ignoring letter case and extra spaces. It is never logged.
- **NOTE-05** Sample mode accepts a note and ignores it, because its recipes are fixed.

## Requirements: calories

- **CAL-01** Each recipe and each planned meal has `calories_per_serving`: Gemini's estimate, a whole number from 1 to 5,000, or null. An estimate that can't be used becomes null, and the recipe is kept.
- **CAL-02** Pages show it as "About 450 kcal" per serving. It is an estimate, not nutrition advice.
- **CAL-03** A weekly plan shows a total for each day: one serving of each of its three meals. If a meal has no estimate, the day has no total.
- **CAL-04** The estimate is saved with the recipe or the plan. Recipes and plans saved before this step have none.

## Requirements: photos

- **IMG-01** After Gemini answers, the core API looks for a similar dish on TheMealDB through `recipe-search`, using up to 3 main ingredients of each recipe. This also runs for the full recipe of a planned meal. A dish counts as similar if it shares a word with the recipe's title.
- **IMG-02** Only addresses under `https://www.themealdb.com/images/` are accepted, from the search and when saving. A photo that Gemini returns is ignored.
- **IMG-03** A dish is used only if its own ingredients pass the diet check (REC-04) for the recipe. Two recipes in one answer don't share a photo.
- **IMG-04** The photo search shares the 6 seconds of MCP-06. If it fails or runs out of time, the recipe has no photo and generation still succeeds.
- **IMG-05** The page labels the photo "Similar dish, not this exact recipe" and links to the dish. Without a photo it shows a placeholder. The photo is saved with the recipe, and kept with a cached answer.

Sample recipes have fixed photo addresses, so sample mode never calls the search. The browser loads photos straight from TheMealDB, so they need internet access.

## Requirements: switching pages

- **KEEP-01** The values of both forms, and the generated recipes with their saved state, are still there when the user moves to another page of the app and comes back. A recipe that was saved can't be saved twice this way. If it is deleted, it can be saved again.
- **KEEP-02** They are kept in the page's memory only. Signing out, an expired session or a reload clears them, so another user of the same browser never sees them. Leaving the Generate page during a generation still cancels it, and the form values stay.

## Data

Migration `0006` adds `calories_per_serving` (integer, nullable, checked from 1 to 5,000) to `recipes` and `meal_plan_entries`. Migration `0007` adds `photo` (JSON, nullable) to `recipes`.

## Left out

- Tracking what the user really ate, calorie goals, and other nutrition data.
- Pictures made by AI, because Gemini's free tier doesn't include them. Photos for planned meals before their full recipe is opened.

## Acceptance criteria

- **AC-NOTE-01** `[test]` Given only a note, when I generate, then I get recipes, and the prompt has the note as data. A note over 500 characters gets `422`. (NOTE-01 to 03)
- **AC-NOTE-02** `[test]` Given two requests that differ only in their note, then they don't share a cached answer. (NOTE-04)
- **AC-CAL-01** `[test]` Given an unusable estimate from Gemini, then the recipe is kept with null calories. (CAL-01)
- **AC-CAL-02** `[test]` Given a plan, then each day has the sum of its three meals, or null when one is missing. (CAL-03)
- **AC-KEEP-01** `[e2e]` Given filled-in forms and generated recipes, when I visit other pages and come back, then they are still there. After I sign out and in again, they are gone. (KEEP-01, KEEP-02)
- **AC-IMG-01** `[test]` Given matches on TheMealDB, then a recipe gets the most similar dish that suits its diet, or no photo. (IMG-01, IMG-03)
- **AC-IMG-02** `[test]` Given a photo address on another website, when I save a recipe with it, then I get `422`. (IMG-02)
- **AC-IMG-03** `[test]` Given the search is down or slow, then I still get recipes, without photos, and at most 6 seconds are added. (IMG-04)
