# 0009: Real recipes as inspiration, through an MCP server

**Status:** Accepted, with the details in the step 6 spec

**Context.** Gemini writes recipes from what it already knows. Showing it a few real recipes could give more grounded ideas, and lets us link to where an idea came from.

**Decision.** After the core app works, add a small MCP server named `recipe-search`, in its own container, with two tools:

- `search_recipes` finds recipes by a main ingredient.
- `get_recipe` returns one recipe in full.

Its data comes from TheMealDB's official API. Our backend calls the tools, passes a few matches to Gemini as inspiration, and returns the source links. If the search fails, finds nothing or is slow, generation carries on without it.

**Rules for using TheMealDB**

- Fetch the full recipe before using its ingredients or instructions. Filter results are only summaries.
- The free key filters by one ingredient at a time. Search by the main ingredient and compare the rest ourselves.
- Ingredients and measures come in numbered pairs, 1 to 20. Some are blank or missing. Never invent a missing quantity.
- Its names, categories and tags never count as proof that a recipe suits a diet, allergy or religious need. Our own dietary checks still run on everything Gemini returns.
- Generated recipes are shown as AI-generated and "inspired by" a source, never as TheMealDB's own recipe.
- Show "Recipe data and imagery: TheMealDB" with a link wherever its data appears, and keep the source ID and link with a saved recipe.
- The key is a setting. The free key, `1`, is only for development and education. A public launch needs a paid key.

**Why.**

- **MCP instead of a direct API call:** for this app alone, a direct call would be simpler. With MCP, other AI tools, such as the coding agent, can use the same search.
- **Our backend calls the tools, not Gemini:** Gemini can call only MCP servers it can reach online, and ours runs inside Docker. It also keeps the number of calls under our control.
- **A recipe database instead of Google Search:** search through Gemini isn't on the free tier, and its terms restrict storing results, which doesn't suit an app that saves recipes. TheMealDB's terms allow copying and changing content returned by its official API.

**Consequences.** One more container and an outside service to depend on. Tests use recorded sample responses. The recipes spec must leave one clear place to add inspiration, without building it early.

**Sources**

- https://themealdb.com/AGENTS.md
- https://themealdb.com/documentation
- https://www.themealdb.com/terms_of_use.php
- https://ai.google.dev/gemini-api/terms
