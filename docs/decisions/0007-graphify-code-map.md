# 0007: Graphify as a code map for development

**Status:** Accepted

**Context.** The project is built with a coding agent in several steps. Finding what a change or bug touches gets harder as the code grows.

**Decision.** Use Graphify to build a local graph of the code that a developer or the coding agent can query. It is optional and installed per developer. The app, its containers, the tests and CI don't depend on it.

- Index code only, with `--code-only`. This runs on the developer's computer and needs no API key. Docs are left out because Graphify would send them to an AI model.
- Keep `graphify-out/` out of Git, because it is generated.
- Review any change its installer makes to `AGENTS.md` before committing it.

**Why.** Questions such as "what calls this function?" can be answered from the graph, which should help when fixing bugs or judging the effect of a change. We have not measured the benefit.

**Consequences.** The graph can be out of date or incomplete, so the source code and tests have the final word. It adds little while the codebase is small.

**Source:** https://github.com/Graphify-Labs/graphify
