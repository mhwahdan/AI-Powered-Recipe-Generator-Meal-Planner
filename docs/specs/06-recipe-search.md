# 06: Recipe search over MCP

**Status:** Approved
**Depends on:** `02-recipes.md`, decision 0009
**Tasks:** `docs/tasks/step-6.md`

## User stories

- As a user, I get ideas based on real recipes, and I can see which ones inspired them.
- As a developer, I can use the same recipe search from my own AI tools.

## How it works

1. The user generates recipes with at least one ingredient.
2. The core API asks the `recipe-search` container, over MCP, for real recipes that match.
3. Up to 3 matches go into the Gemini prompt as inspiration.
4. The answer lists those recipes with links. If the search fails, generation carries on without it.

## Requirements: the MCP server

- **MCP-01** `recipe-search` is a small MCP server in `app/recipe_tools`, using the official `mcp` package over Streamable HTTP. It runs from the backend image in its own container, on the network `web`, with no published port, database password or Gemini key.
- **MCP-02** The tool `search_recipes(ingredient)` returns up to 10 recipes that use a main ingredient, each with an ID, a title and, since step 7, the address of its photo.
- **MCP-03** The tool `get_recipe(recipe_id)` returns one recipe in full: ID, title, ingredients with measures, instructions, and its page on TheMealDB. Blank ingredient slots are skipped, and a missing measure stays null.
- **MCP-04** Its data comes only from TheMealDB's official API, with a limit of 3 seconds for each call. "Nothing found" is an empty result, and a failure is a clear tool error. Answers are checked before they are used.
- **MCP-05** The key is the setting `MEALDB_API_KEY`, which defaults to `1`, TheMealDB's development key. It never appears in logs.

## Requirements: using it

- **MCP-06** The core API searches by the first 2 ingredients of the request, picks the 3 recipes that share the most ingredients with it, and fetches those in full. The whole search takes at most 6 seconds. After that, generation continues with what was found, or without inspiration. Since step 7, the photo search (IMG-04) shares these 6 seconds.
- **MCP-07** The recipes go into the prompt as data, separate from our instructions, with instructions cut to 1,000 characters each. The prompt asks for new recipes and forbids copying.
- **MCP-08** TheMealDB's categories and tags never count as proof that a recipe suits a preference. REC-03 and REC-04 still check everything Gemini returns.
- **MCP-09** `GeneratedRecipes` gets `inspired_by`: a list of up to 3 items with `source_id`, `title` and `url`. It is empty when nothing was used. If the answer comes from the cache (SAVE-01), the list is kept with it.
- **MCP-10** A recipe can be saved with its `inspired_by` list, and returns it when read. Only links to `https://www.themealdb.com/` are accepted.
- **MCP-11** Pages show "Inspired by" with links to those recipes, and "Recipe data: TheMealDB" with a link, wherever the list isn't empty. Recipes stay marked as AI-generated. Photos are covered by `07-recipe-extras.md`.
- **MCP-12** Sample mode never calls the search. The inspiration search doesn't run for a request without ingredients, or for a planned meal. Tests use recorded answers. No test or CI job calls TheMealDB.

**Contract changes.** The task that builds this makes exactly these, in both contracts: the schema `Inspiration` with the three fields in MCP-09, and the field `inspired_by` in `GeneratedRecipes` and `Recipe` (required) and in `RecipeContent` (optional, empty by default, at most 3 items).

## Data

One migration adds the column `inspired_by` (JSON, not null, an empty list by default) to `recipes`.

## Left out

- Letting users search TheMealDB directly, and inspiration for weekly plans.

## Acceptance criteria

- **AC-MCP-01** `[test]` Given recorded answers, when an MCP client lists and calls both tools, then it gets the results in MCP-02 and MCP-03, including a recipe with blank slots and a missing measure. (MCP-01 to 04)
- **AC-MCP-02** `[test]` Given the search works, when I generate, then the prompt has up to 3 recipes and `inspired_by` lists them. (MCP-06, 07, 09)
- **AC-MCP-03** `[test]` Given the search is down, slow, empty or returns nonsense, when I generate, then I still get recipes, `inspired_by` is empty, and at most 6 seconds are added. (MCP-06)
- **AC-MCP-04** `[test]` Given a found recipe with chicken and the preference `vegan`, then no returned recipe contains chicken. (MCP-08)
- **AC-MCP-05** `[test]` Given a link to another website, when I save a recipe with it, then I get `422`. (MCP-10)
- **AC-MCP-06** `[manual]` Given a real key and internet access, when I generate with "chicken", then the page shows links that open the right recipes. (MCP-11)
