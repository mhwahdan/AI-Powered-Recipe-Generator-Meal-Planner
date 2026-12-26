# Step 2 tasks: recipes

These tasks split `docs/specs/02-recipes.md`. The rules in "How to use this file" in `step-1.md` apply here too. In each task, change the listed operations from `draft` to `ready` in the contract files. That is the only change allowed there.

## Progress

- [ ] 2.01 Generate recipes
- [ ] 2.02 Save, list, view and delete recipes
- [ ] 2.03 Recipe pages

---

## 2.01 Generate recipes

**Builds:** REC-01 to REC-10, REC-14 *(part)*
**Proves:** AC-REC-01 to AC-REC-06
**Operations:** `generateRecipes`

- Add the interface in `app/ai`, then the sample implementation, then the real one.
- Add the dietary check as its own small module with its word lists.
- Add the endpoint. Don't open a database session in it.
- Add `google-genai`, and `GEMINI_MODEL` to the settings, `compose.yaml` and `.env.example`.
- Read the SDK's current documentation before using the Interactions API.

**Done when**
- The listed criteria pass.
- No test or CI job needs a Gemini key or the internet.

## 2.02 Save, list, view and delete recipes

**Builds:** REC-11 to REC-15
**Proves:** AC-REC-07 to AC-REC-11
**Operations:** `listRecipes`, `saveRecipe`, `getRecipe`, `deleteRecipe`

- Add the migration, the database code and the four endpoints.
- Listing a page takes a fixed number of queries, however many recipes it holds.

**Done when**
- The listed criteria pass, and the migration works both up and down.

## 2.03 Recipe pages

**Builds:** REC-16 to REC-22
**Proves:** AC-REC-12, AC-REC-13, AC-REC-15
**Operations:** all five BFF operations

- Add the BFF operations and regenerate the frontend's API types.
- Build the three pages and the header links.
- Add the browser test. If task 1.19 isn't merged yet, stop and say so.

**Done when**
- The listed criteria pass in the running app. Every operation of this step is `ready`.
- The user has been asked to do AC-REC-14, which needs their key.
