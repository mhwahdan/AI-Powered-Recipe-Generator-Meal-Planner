# Step 6 tasks: recipe search over MCP

These tasks split `docs/specs/06-recipe-search.md`. The rules in "How to use this file" in `step-1.md` apply here too.

## Progress

- [x] 6.01 The MCP server
- [x] 6.02 Inspiration in recipes

---

## 6.01 The MCP server

**Builds:** MCP-01 to MCP-05
**Proves:** AC-MCP-01

- Add the `mcp` package, the server and its container. Read the package's current documentation first.
- Import rules: `app/recipe_tools` imports only `app/shared`.

**Done when**
- The listed criterion passes, and the container is healthy in Compose.

## 6.02 Inspiration in recipes

**Builds:** MCP-06 to MCP-12
**Proves:** AC-MCP-02 to AC-MCP-05

- Make the contract changes the spec lists, and no others.
- Add the search to recipe generation, the migration, the BFF fields and the pages.

**Done when**
- The listed criteria pass, and the user has been asked about AC-MCP-06, which needs their key.
