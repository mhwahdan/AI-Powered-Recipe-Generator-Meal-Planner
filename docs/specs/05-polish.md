# 05: Polish and delivery

**Status:** Approved
**Depends on:** `02-recipes.md`, `03-meal-plans.md`, `04-ratings-and-stats.md`, decisions 0004 and 0011
**Tasks:** `docs/tasks/step-5.md`

## User stories

- As the owner of the Gemini key, I don't pay twice for the same request, and one user can't use up my quota.
- As a reviewer, I can run the exact images that passed CI, without building them.

## Requirements: fewer Gemini calls

- **SAVE-01** A successful answer to `POST /api/recipes/generate` is kept in Redis for 24 hours. The same request then returns it without calling Gemini. Requests are the same if the ingredients match in any order, letter case or spacing, and the preferences, servings, count, note (step 7) and model match. Kept answers hold no user ID, and are shared between users. Since step 7, an answer can repeat something from the user's note, but another user gets it only by sending the same note with the same other choices.
- **SAVE-02** `GenerateRecipesRequest` gets the optional field `fresh`, false by default. With `fresh`, the kept answer is ignored and replaced. The Generate page shows a **Generate again** button after the results, which sends it.
- **SAVE-03** Each user can start 40 generations a day, and the demo account 20. A day is a UTC day. One recipe request, one meal plan and one full recipe for a planned meal each count as one. Answers from the cache, and requests refused as invalid, don't count.
- **SAVE-04** Above the limit, the response is `429` with the new code `daily_limit_reached`, and the page says when the user can try again. A meal plan over the limit is refused before a job is created.
- **SAVE-05** The count is kept in Redis with one atomic operation, so requests at the same moment, or through two copies of the API, can't pass the limit.
- **SAVE-06** If Redis can't be reached, recipes are still generated, without the cache or the limit, and a warning is logged.
- **SAVE-07** Sample mode uses neither the cache nor the limit.

| Variable | Default | Used by | Purpose |
|---|---|---|---|
| `DAILY_GENERATION_LIMIT` | `40` | `core-api` | Generations a day for each user |
| `DEMO_DAILY_GENERATION_LIMIT` | `20` | `core-api` | Generations a day for the demo account |

**Contract changes.** The task that builds this makes exactly these: the field `fresh` (boolean, default false) in `GenerateRecipesRequest`, and a `429` response with the `Error` shape on `generateRecipes`, `generateMealPlan`, `createEntryRecipe` and their BFF versions. It also adds `daily_limit_reached` to the overview's table of error codes.

## Requirements: published images

- **PUB-01** After every other job passes on a push to `main`, a `publish` job builds the backend and frontend images and pushes them to GitHub's container registry, tagged with the full commit ID and `main`. They run on both `linux/amd64` and `linux/arm64`.
- **PUB-02** Pushing a tag such as `v1.0.0` runs all the checks, publishes both images with that version and as `latest`, and creates a GitHub release with generated notes.
- **PUB-03** Only these jobs get permission to write packages or releases. Pull requests never publish. No secret is used except the token that GitHub gives each run.
- **PUB-04** `ci-passed` keeps its meaning and doesn't depend on publishing.
- **PUB-05** `compose.images.yaml` lets someone run the published images: `docker compose -f compose.yaml -f compose.images.yaml up --no-build`. `IMAGE_TAG` chooses the version and defaults to `latest`.

## Requirements: finish

- **FIN-01** An unknown page address shows a "page not found" message with a link home.
- **FIN-02** Every page is checked at 360, 768 and 1280 px, with the keyboard only, and in its loading, empty and error states. What looks broken or inconsistent is fixed. No new features are added.
- **FIN-03** The README covers the brief's eight topics: summary, getting started, how to run it, API routes and usage, frontend and backend overview, data schema, Gemini integration, and known limits. It also says how specs and AI were used to build the project, and how to run the published images. Screenshots show the main pages.
- **FIN-04** A new reader can follow the README from a fresh clone, with and without a Gemini key.

## Left out

- Deploying to a server (decision 0011), signed images and vulnerability scanning.

## Acceptance criteria

- **AC-SAVE-01** `[test]` Given the same request twice, with the ingredients in another order and letter case, then the AI is called once. With `fresh`, it is called again, and the new answer is kept. (SAVE-01, 02)
- **AC-SAVE-02** `[test]` Given a limit of 3, when I send 5 different requests at once, then exactly 3 succeed and 2 get `429`. The next UTC day I can generate again. Cached answers still work at the limit. (SAVE-03 to 05)
- **AC-SAVE-03** `[test]` Given Redis can't be reached, when I generate recipes, then I still get them. (SAVE-06)
- **AC-SAVE-04** `[test]` Given a user at the limit, when they start a meal plan, then they get `429` and no job exists. (SAVE-04)
- **AC-PUB-01** `[ci]` Given a push to `main` with all checks green, then both images exist with that commit's tag for both platforms. A pull request publishes nothing. (PUB-01, 03)
- **AC-PUB-02** `[manual]` Given the published images, when I use the command in PUB-05 in a folder with no local images, then the app starts and the demo sign-in works. (PUB-05)
- **AC-FIN-01** `[manual]` Given only the README and a fresh clone, then I can start the app, sign in, generate, save and rate a recipe, make a plan and see the stats. (FIN-03, 04)

## Steps for the user

1. New packages on GitHub start private. After the first publish, open each package's settings and make it public.
2. When you're happy with the result, approve the version tag `v1.0.0`.
