# Step 3 tasks: weekly meal plans

These tasks split `docs/specs/03-meal-plans.md`. The rules in "How to use this file" in `step-1.md` apply here too. In each task, change the listed operations from `draft` to `ready` in the contract files. That is the only change allowed there.

## Progress

- [x] 3.01 Jobs, worker and plan generation
- [x] 3.02 Saved plans and meal recipes
- [x] 3.03 Meal plan pages

---

## 3.01 Jobs, worker and plan generation

**Builds:** PLAN-01 to PLAN-12, PLAN-27, PLAN-28
**Proves:** AC-PLAN-02 to AC-PLAN-06, AC-PLAN-11, and AC-PLAN-01 except reading the plan through the API
**Operations:** `generateMealPlan`, `getActiveJob`, `getJob`

- Add the migration for all three tables.
- Add the second AI method, then the job function as plain Python that a test can call without RQ.
- Add RQ, the three endpoints and the `meal-plan-worker` container.
- Add the check in AC-PLAN-11 to the `app` CI job.

**Done when**
- The listed criteria pass.
- Stopping `meal-plan-worker` in the middle of a job never leaves the user unable to start another.

## 3.02 Saved plans and meal recipes

**Builds:** PLAN-13 to PLAN-17
**Proves:** AC-PLAN-01, AC-PLAN-07 to AC-PLAN-09
**Operations:** `listMealPlans`, `getMealPlan`, `deleteMealPlan`, `createEntryRecipe`, `unlinkEntryRecipe`

**Done when**
- The listed criteria pass, and `deleteRecipe` returns `409` for a linked recipe.

## 3.03 Meal plan pages

**Builds:** PLAN-18 to PLAN-26
**Proves:** AC-PLAN-10, AC-PLAN-12, AC-PLAN-14
**Operations:** all seven BFF operations

- Add the BFF operations and regenerate the frontend's API types.
- Reuse the form from the Generate page instead of copying it.
- Build both pages, the header link and the browser test.

**Done when**
- The listed criteria pass in the running app. Every operation of this step is `ready`.
- The user has been asked to do AC-PLAN-13, which needs their key.
