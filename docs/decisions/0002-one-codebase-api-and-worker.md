# 0002: One backend codebase, run as an API and a worker

**Status:** Accepted

**Context.** Weekly plans are slow to generate and should not hold a web request open. We considered separate auth, recipe and AI services behind a gateway.

**Decision.** Keep one backend codebase and one database. Run it as two containers: the API, and a worker for meal plans. Gemini code stays in its own module.

**Why.** The two parts can run and scale separately without the cost of a full split, which would add network calls, more setup and more ways to fail to a one-week project.

**Update.** Decision 0008 adds a third entry point, the BFF, to the same codebase. Decision 0012 hands accounts to Supabase Auth, an existing service, so we don't write one.

**Consequences.** The API and worker share a schema and are deployed together. The Gemini module could become its own service later.
