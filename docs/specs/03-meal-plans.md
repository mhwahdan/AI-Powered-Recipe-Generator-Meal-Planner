# 03: Weekly meal plans

**Status:** Approved
**Depends on:** `02-recipes.md`, decisions 0002, 0003 and 0004
**Tasks:** `docs/tasks/step-3.md`
**Core API operations:** `generateMealPlan`, `getActiveJob`, `getJob`, `listMealPlans`, `getMealPlan`, `deleteMealPlan`, `createEntryRecipe`, `unlinkEntryRecipe`
**BFF operations:** `bffGenerateMealPlan`, `bffGetJob`, `bffGetMealPlansPage`, `bffGetMealPlanWeek`, `bffDeleteMealPlan`, `bffCreateEntryRecipe`, `bffUnlinkEntryRecipe`

## User stories

- As a user, I get a plan for 7 days with breakfast, lunch and dinner, based on my ingredients or how I eat.
- As a user, I can leave or reload the page while my plan is being made, and still find it.
- As a user, I open a planned meal to get its full recipe.

## How it works

1. The core API saves a job in PostgreSQL, puts its ID on a Redis queue and answers `202` at once.
2. The `meal-plan-worker` container takes the ID, asks Gemini for 21 short meals, and saves the plan.
3. The page asks for the job's status every 2 seconds until it ends, then opens the plan.
4. A meal's full recipe is generated only when the user opens it, then saved.

## Requirements: jobs

- **PLAN-01** `POST /api/meal-plans/generate` needs at least one ingredient, dietary preference or note, as in REC-01. It saves a `queued` job and returns it with `202`.
- **PLAN-02** Each user has at most one job that is `queued` or `running`. A second request returns `409` with `job_in_progress`. A unique index enforces this, so two requests at once can't both succeed.
- **PLAN-03** If the job can't be put on the queue, it is deleted and the response is `503` with `service_unavailable`.
- **PLAN-04** The worker changes a job from `queued` to `running` in one conditional update. If that changes nothing, it stops, so a job delivered twice runs once.
- **PLAN-05** The plan, its 21 meals and the job's change to `succeeded` are saved in one transaction, and only if the job is still `running`.
- **PLAN-06** A job that fails becomes `failed`, with an error in the `Error` shape that is safe to show. RQ's own retries are off.
- **PLAN-07** A job can be lost, for example when the worker is stopped. A job that is still `queued` after 10 minutes, or `running` after 4 minutes, is changed to `failed` with the code `service_unavailable`. This happens when the user next asks for a job or starts a new one, so no extra process is needed.
- **PLAN-08** `GET /api/jobs/{job_id}` returns one of the user's jobs. `GET /api/jobs/active` returns their `queued` or `running` job, or null.

## Requirements: generating the plan

- **PLAN-09** The AI interface from REC-06 gets a second method that returns a title and 21 meals. Each meal has a day, a meal type, a title, one sentence of description, its main ingredients and, since step 7, estimated calories (CAL-01). The main ingredients are used only for the dietary check, and aren't stored.
- **PLAN-10** An answer is usable only if every day from 1 to 7 has exactly one breakfast, lunch and dinner, and every meal passes the dietary check from REC-04.
- **PLAN-11** The table in REC-08 applies, with a limit of 2 minutes instead of 60 seconds. REC-09 applies too. No database transaction is open while waiting (GEN-07).
- **PLAN-12** Sample mode builds a full week that suits the chosen preferences. Meals may repeat within the week. It takes about 3 seconds, so that the progress display can be seen. Tests set this to zero.

## Requirements: saved plans

- **PLAN-13** `GET /api/meal-plans` lists the user's plans as in GEN-05, without their meals. `GET /api/meal-plans/{plan_id}` returns one with its 21 meals in order of day and meal.
- **PLAN-14** `DELETE /api/meal-plans/{plan_id}` deletes the plan and its meals. Recipes linked to it stay saved.
- **PLAN-15** `POST /api/meal-plans/{plan_id}/entries/{entry_id}/recipe` generates one recipe for that meal's title and description, with the plan's preferences and servings, following REC-03 to REC-09. It saves the recipe, links it to the meal and returns it. If the meal already has a recipe, that one is returned without calling Gemini. If two requests arrive together, both return the same recipe and only one is saved.
- **PLAN-16** `DELETE` on the same address removes the link and returns `204`, also when there was none. The recipe stays saved.
- **PLAN-17** Deleting a recipe that is linked to a meal returns `409` with `recipe_in_use`. The database enforces this too.

## Requirements: BFF

- **PLAN-18** `GET /bff/meal-plans` returns one page of plans together with the active job, or null.
- **PLAN-19** `GET /bff/meal-plans/{plan_id}` returns the week as 7 days in order, each with `breakfast`, `lunch` and `dinner`. Since step 7, each day also has its total calories (CAL-03).
- **PLAN-20** The other operations pass through to the core API, as in REC-16.

## Requirements: pages

- **PLAN-21** `/meal-plans` has the same form as the Generate page, without the number of recipes, and the list of saved plans with **Previous** and **Next**.
- **PLAN-22** While a job is active, the form is replaced by a progress message that says it can take a couple of minutes, and that leaving the page is fine. This also appears after a reload. When the job succeeds, the page opens the plan. When it fails, the form returns with the error.
- **PLAN-23** `/meal-plans/<id>` shows the week: a grid on wide screens, and a list of days on narrow ones. It has a **Delete plan** button that asks for confirmation.
- **PLAN-24** Each meal has a **Get full recipe** button with a loading state, which then opens the saved recipe. A meal that has a recipe shows **View recipe** and **Remove from plan** instead.
- **PLAN-25** If deleting a recipe returns `recipe_in_use`, the recipe page says that a meal plan uses it, and where to remove it.
- **PLAN-26** The header gets the link **Meal plans**.

## The worker container

- **PLAN-27** `meal-plan-worker` uses the backend image and runs an RQ worker. It is on the networks `web` and `data`, starts after `setup` succeeds and `redis` is healthy, and publishes no port. It gets the database password of `app` and the Gemini settings. When stopped, it gets 10 seconds to finish. The `core-api` container gets the Redis address.
- **PLAN-28** Sessions and jobs share one Redis server but never the same keys.

RQ's worker needs Linux, which the container provides. On Windows, tests call the job function directly, and one test through the real queue runs in CI.

## Data

One migration adds three tables to the schema `app`. IDs are UUIDs, and times are timestamps with time zone.

| Table | Columns |
|---|---|
| `generation_jobs` | `id`, `user_id`, `status`, `input` (JSON), `meal_plan_id` (null allowed, set to null if the plan is deleted), `error` (JSON, null allowed), `created_at`, `started_at` and `finished_at` (null allowed). Unique index on `user_id` where the status is `queued` or `running` |
| `meal_plans` | `id`, `user_id`, `title`, `dietary_preferences` (text array), `servings`, `created_at`. Index on `user_id`, `created_at` descending, `id` |
| `meal_plan_entries` | `id`, `meal_plan_id` (deleted with the plan), `day` (1 to 7), `meal`, `title`, `description`, `recipe_id` (null allowed; the recipe can't be deleted while linked). Unique on `meal_plan_id`, `day`, `meal`. Index on `recipe_id`. Step 7 adds `calories_per_serving` |

## Left out

- Changing or replacing single meals, choosing a start date, cancelling a job, and shopping lists.
- A percentage for progress, because Gemini doesn't report one.

## Acceptance criteria

- **AC-PLAN-01** `[test]` Given sample mode, when I start a plan and its job runs, then the job succeeds and the plan has 21 meals, one for each day and meal type. (PLAN-01, 05, 09, 12, 13)
- **AC-PLAN-02** `[test]` Given two requests at the same moment, then one gets `202` and the other `409`. After the job ends, I can start another. (PLAN-02)
- **AC-PLAN-03** `[test]` Given Redis can't be reached, when I start a plan, then I get `503` and no job is left behind. (PLAN-03)
- **AC-PLAN-04** `[test]` Given a job delivered twice, then one plan is saved. (PLAN-04)
- **AC-PLAN-05** `[test]` Given an AI answer with a missing dinner, a repeated breakfast or a meal that breaks a preference, twice in a row, then the job fails with `ai_invalid_response` and no plan is saved. (PLAN-06, 10, 11)
- **AC-PLAN-06** `[test]` Given a job that has been `running` for over 4 minutes, when I ask for it, then it is `failed` and I can start another. If the old worker then finishes, no plan is saved. (PLAN-05, 07)
- **AC-PLAN-07** `[test]` Given another user's job, plan or meal, when I use any operation on it, then I get `404` and nothing changes. (GEN-02)
- **AC-PLAN-08** `[test]` Given a meal without a recipe, when two requests ask for it at once, then both return the same recipe and one is saved. Asking again doesn't call the AI. (PLAN-15)
- **AC-PLAN-09** `[test]` Given a recipe linked to a meal, when I delete the recipe, then I get `409`. After I remove it from the plan or delete the plan, I can delete it. (PLAN-14, 16, 17)
- **AC-PLAN-10** `[test]` Given a plan and an active job, when I use the BFF, then the list includes the job, and the week has 7 days in order with 3 meals each. (PLAN-18, 19)
- **AC-PLAN-11** `[ci]` Given the running containers, when a plan is started, then the real worker completes it. (PLAN-27)
- **AC-PLAN-12** `[e2e]` Given the demo account in sample mode, when I start a plan and reload the page, then I still see progress, and the plan opens when it's ready. **Get full recipe** then opens a recipe. (PLAN-21 to 24)
- **AC-PLAN-13** `[manual]` Given a real key, when I start a plan with a preference, then a sensible week appears within 2 minutes. (PLAN-11)
- **AC-PLAN-14** `[manual]` Given a 360 px wide screen, then the week is readable without scrolling sideways. (PLAN-23, GEN-10)
