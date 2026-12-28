# 02: Recipes

**Status:** Approved
**Depends on:** `00-overview.md`, `01-setup-and-auth.md`, decision 0004
**Tasks:** `docs/tasks/step-2.md`
**Core API operations:** `generateRecipes`, `listRecipes`, `saveRecipe`, `getRecipe`, `deleteRecipe`
**BFF operations:** `bffGenerateRecipes`, `bffListRecipes`, `bffSaveRecipe`, `bffGetRecipe`, `bffDeleteRecipe`

## User stories

- As a user, I enter the ingredients I have, or how I eat, and get recipes I can cook.
- As a user, I save the recipes I like, find them again later, and delete those I don't want.
- As a reviewer without a Gemini key, I can try all of this with sample recipes.

## Requirements: generating

- **REC-01** `POST /api/recipes/generate` returns 1 to `count` recipes and saves nothing. The request needs at least one ingredient or dietary preference or, since step 7, a note (NOTE-02). Otherwise it returns `422` with the field `ingredients`.
- **REC-02** The prompt gives the user's ingredients to Gemini as data, separate from our instructions. It asks for recipes that mainly use them, suit every chosen preference and serve the requested number of people. Common staples such as oil, salt and spices may be added.
- **REC-03** Every generated recipe is checked against `RecipeContent` before it is returned. We set `dietary_tags` ourselves to the preferences in the request, and never use tags from Gemini.
- **REC-04** Every generated recipe also gets a basic dietary check. A recipe is dropped if an ingredient name contains a word that a chosen preference excludes, such as "chicken" for `vegan`.
  - Word lists cover `vegetarian`, `vegan`, `pescatarian`, `gluten_free`, `dairy_free`, `nut_free`, `halal` and `kosher`. There is no check for `low_carb`.
  - Whole words are compared, ignoring case and simple plurals. Known safe phrases are removed first, such as "coconut milk" and "peanut butter" for `dairy_free`, "rice flour" for `gluten_free`, and "nutmeg" and "butternut squash" for `nut_free`.
  - The lists are plain data in one file. This is a safety net, not a guarantee, and the page says so.
- **REC-05** If some recipes fail REC-03 or REC-04, the good ones are returned. If none are left, the answer counts as unusable.

## Requirements: calling Gemini

- **REC-06** All AI calls go through one interface in `app/ai`, with a real and a sample implementation (GEN-06). Routes and business code never import the Gemini SDK.
- **REC-07** The real one uses the `google-genai` SDK's Interactions API with a JSON schema for the answer, `store=False`, a low thinking level and a limit on the answer's length. The model comes from `GEMINI_MODEL`, which defaults to `gemini-3.5-flash-lite`.
- **REC-08** One generation takes at most 60 seconds, including retries. The SDK's own retries are off. These are the outcomes:

| What happens | What we do | Final response |
|---|---|---|
| Connection error or a `5xx` from Gemini | Retry, at most twice | `503` `ai_unavailable` |
| Unusable or cut-off answer | Retry, at most once | `502` `ai_invalid_response` |
| `429`, quota used up | No retry | `503` `ai_unavailable` |
| Key refused, or any other `4xx` | No retry. Log an error that says to check the settings | `503` `ai_unavailable` |
| The 60 seconds run out | Stop | `504` `ai_timeout` |

- **REC-09** Each Gemini call logs the model, time taken, tokens used and outcome. It never logs the prompt, the answer or the key.
- **REC-10** Sample mode uses a fixed set of at least 8 recipes. It returns those that suit every chosen preference, with the most matching ingredients first. Any combination of preferences returns at least one. Sample recipes are always for 2 servings, and pass the same checks as real ones.

## Requirements: saved recipes

- **REC-11** `POST /api/recipes` saves a recipe for the signed-in user and returns `201`. Saving the same recipe twice creates two.
- **REC-12** `GET /api/recipes` returns the user's recipes newest first, as in GEN-05. Recipes saved at the same moment have a stable order. A page past the end has no items and the correct `total`.
- **REC-13** `GET` and `DELETE /api/recipes/{recipe_id}` follow GEN-02. Deleting also removes the recipe's ingredients. The contract lists `409` with `recipe_in_use`, which can't happen until step 3.
- **REC-14** All text is trimmed before its length is checked. Text that contains a null character is refused with `422`, because PostgreSQL can't store it. Repeated dietary preferences and tags are removed.
- **REC-15** `rating` is always null until step 4.

## Requirements: BFF

- **REC-16** The five BFF operations pass requests through to the core API and return its answer, using the shared token renewal (BFF-08) and `Origin` check (BFF-11). Request and response shapes used by both apps live in `app/shared`.

## Requirements: pages

- **REC-17** `/` becomes the Generate page. It has a way to add and remove ingredients, a checkbox for each dietary preference, and the number of servings. The button stays disabled until there is an ingredient, a preference or, since step 7, a note.
- **REC-18** While generating, the page shows a loading indicator and says that it can take up to a minute. If it fails, the message says what the user can do, and the entered values stay in place.
- **REC-19** Each result shows its title, time, servings, tags, ingredients and numbered steps, with a **Save** button. After saving, the button becomes a link to the saved recipe. A line above the results says the recipes are AI-generated, and to check the ingredients if you have an allergy.
- **REC-20** `/recipes` lists saved recipes with **Previous** and **Next**, and keeps the page number in the address. With none saved, it links to the Generate page.
- **REC-21** `/recipes/<id>` shows the whole recipe and a **Delete** button that asks for confirmation. After deleting, the user returns to the list. A missing recipe shows a "not found" message with a link to the list.
- **REC-22** The header gets the links **Generate** and **Saved recipes**. Recipe text is always shown as plain text, never as HTML.

## Data

One migration adds both tables to the schema `app`.

| `recipes` | Type |
|---|---|
| `id` | UUID, primary key |
| `user_id` | UUID, not null, no foreign key |
| `title` | varchar(200), not null |
| `instructions` | text, not null |
| `dietary_tags` | text array, not null |
| `servings` | integer, not null, 1 to 12 |
| `total_minutes` | integer, null allowed, 1 to 10080 |
| `created_at` | timestamp with time zone, not null |

Index on `user_id`, `created_at` descending, `id`. Later steps add the columns `inspired_by` (step 6), `calories_per_serving` and `photo` (step 7).

| `recipe_ingredients` | Type |
|---|---|
| `recipe_id` | UUID, foreign key to `recipes`, deleted with it |
| `position` | integer, from 1. Primary key together with `recipe_id` |
| `name` | varchar(100), not null |
| `quantity` | varchar(60), null allowed |

## New setting

| Variable | Default | Used by | Purpose |
|---|---|---|---|
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` | `core-api` | The Gemini model |

## Left out

- Editing recipes, and searching or filtering the saved list. Photos came later, in `07-recipe-extras.md`.
- The cache and daily limit that the overview proposes. They came later, in `05-polish.md`.
- Results that weren't saved are lost when the user reloads the page or signs out (`07-recipe-extras.md`).

## Acceptance criteria

Tests use the sample implementation, or a stand-in for the Gemini SDK client. No test calls Gemini.

**Core API**

- **AC-REC-01** `[test]` Given sample mode and `{"ingredients": ["tomato", "cheese", "bread"]}`, when I generate, then I get 1 to 3 recipes that match the contract, and nothing is saved. (REC-01, 10)
- **AC-REC-02** `[test]` Given no ingredients, preferences or note, or 31 ingredients, or an unknown preference, when I generate, then I get `422` naming the field. (REC-01)
- **AC-REC-03** `[test]` Given each single preference and all of them together, when I generate in sample mode, then at least one recipe comes back, and all of them pass the dietary check. (REC-04, 10)
- **AC-REC-04** `[test]` Given `vegan` and an AI answer with one chicken recipe and one lentil recipe, then only the lentil one is returned, tagged `vegan`. The safe phrases in REC-04 are not dropped. (REC-03, 04, 05)
- **AC-REC-05** `[test]` Given each situation in the REC-08 table, then the number of calls and the response match it. A test clock is used instead of waiting. (REC-08)
- **AC-REC-06** `[test]` Given a made-up key and a failing call, then the key, prompt and answer appear in no log or response. (REC-09)
- **AC-REC-07** `[test]` Given a saved recipe, when I read it, then every field and the order of ingredients match what I sent. (REC-11, 13)
- **AC-REC-08** `[test]` Given 25 saved recipes, when I ask for page 2, then I get the 5 oldest and `total` is 25. Page 3 is empty. (REC-12)
- **AC-REC-09** `[test]` Given another user's recipe, when I read or delete it, then I get `404`, it still exists, and it is never in my list. (REC-13)
- **AC-REC-10** `[test]` Given a deleted recipe, then its ingredients are gone from the database and reading it returns `404`. (REC-13)
- **AC-REC-11** `[test]` Given a title of only spaces, or text with a null character, when I save, then I get `422`. (REC-14)

**BFF and pages**

- **AC-REC-12** `[test]` Given a session, when I use each BFF operation, then the core API's status and body come back unchanged, including `404`, `422`, `502` and `504`. (REC-16)
- **AC-REC-13** `[e2e]` Given the demo account in sample mode, when I add an ingredient, generate, save the first recipe, open it from **Saved recipes** and delete it, then it is gone from the list. (REC-17, 19 to 22)
- **AC-REC-14** `[manual]` Given a real key, when I generate with ingredients, with a preference, and with both, then sensible recipes appear within a minute. (REC-02, 07)
- **AC-REC-15** `[manual]` Given a 360 px wide screen and only a keyboard, when I generate, save and delete, then everything is readable and reachable. A failed request keeps what I entered. (REC-17 to 21, GEN-10)
