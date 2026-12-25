# 0008: A backend-for-frontend for the web app

**Status:** Accepted

**Context.** The web app needs sign-in with cookies and data arranged for its pages. Other clients, such as a mobile app, would need different things. We want the design to grow without changing the core API for each client.

**Decision.** Add a backend-for-frontend (BFF) between the React app and the core API. It is a third entry point of the same backend codebase, in its own container.

| | BFF (`/bff`) | Core API (`/api`) |
|---|---|---|
| Used by | The React app only | The BFF, and any client with a token |
| Sign-in | Session cookie, sessions in Redis. Calls Supabase Auth | Checks short-lived access tokens |
| Does | Sessions, cross-site request checks, combining and shaping data for pages | Business rules, PostgreSQL, Gemini, starting jobs |
| Never does | Business rules, or access to PostgreSQL or Gemini | Passwords, cookies, or anything specific to one page |

**Why.**

- **New clients:** a mobile app can get its own BFF, or use tokens directly, without changes to the core API.
- **More copies:** the BFF and core API keep no state in memory that another copy needs, so each can run several copies. So can the worker. Step 1 includes a check with two copies of the BFF and the core API.
- **Safer sign-in:** the browser never receives an access token.
- **Simpler pages:** one BFF call can return everything a page needs, such as a full week of meals.

**What it does not do.** It doesn't make the app faster by itself. PostgreSQL, Redis and Gemini's limits are still shared by every copy.

**Consequences.** Each page request makes one more network hop, and there is another container and contract to maintain. Endpoints that need no shaping are passed through, which adds some repetition. An app this small could work without a BFF. We accept the cost for the separation above.

**Alternative considered.** Letting the React app call the core API directly is simpler, but would put browser cookies and page-specific endpoints in the core API.
