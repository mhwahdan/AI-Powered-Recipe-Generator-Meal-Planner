# 00: Overview

**Status:** Approved

## Goal

A web app where people enter ingredients or dietary preferences and get recipes or a weekly meal plan from Google's Gemini models. They can save, view, rate and delete what they generate.

It is an interview task, intended to take about one week. A working demo of the core features matters more than polish.

## Scope

| In the brief | How we cover it | Step |
|---|---|---|
| Enter ingredients or dietary preferences | Generate page | 2 |
| Generate recipes | Direct request to Gemini | 2 |
| Generate weekly meal plans | Background job with progress | 3 |
| Save and view recipes | Saved recipes page | 2 |
| Ratings and feedback (optional) | 1 to 5 stars with an optional comment | 4 |
| `GET /api/stats` | Endpoint and Stats page | 4 |
| Docker Compose, data kept across restarts | Compose file with a named volume | 1 |
| Loading indicators, pagination (optional) | With each feature | 2 to 4 |
| Unit tests, CI/CD (optional) | Tests and CI from the first step, published images at the end | 1, 5 |
| Responsive design (optional) | Usable with each feature, refined at the end | 1 to 5 |
| README covering the brief's eight topics | Started in step 1, completed at the end | 1 to 5 |

**Added by us:** user accounts, a demo account, Supabase Auth to manage them, and a backend-for-frontend (BFF).

**Added last:** real recipes as inspiration, through a small MCP server (step 6, decision 0009). After the owner's final review: a text box for wishes, calorie estimates, photos of similar dishes, and forms and results that stay when switching pages (step 7).

**Left out:** password reset, email verification, social login, deleting accounts, sharing between users, editing saved recipes, shopping lists, and public deployment.

## How we read the unclear parts of the brief

- **"Gemini Studio"** means the Gemini API, with a key from Google AI Studio.
- **"Saved itineraries"** means saved recipes and meal plans.
- **Weekly plans** have no example endpoint in the brief, so we define our own.
- **`GET /api/stats`** is not explained, so we return totals for the signed-in user.

## Architecture

```
Browser ──> frontend (nginx) ── /bff ──> web-backend ──┬──> auth-service (Supabase Auth) ──> database
   │             │                                     ├──> redis (sessions)
   │             └── /api ──> core-api <───────────────┘
   │                            ├──> database (PostgreSQL)
   │                            ├──> Gemini API
   │                            ├──> auth-service (public keys only)
   │                            ├──> recipe-search (MCP) ──> TheMealDB
   │                            └──> redis (job queue, cache, limits) ──> meal-plan-worker ──> database, Gemini API
   └──> TheMealDB (photos only)
```

| Container | Job | Added in step |
|---|---|---|
| `frontend` | Serves the built React app. Forwards `/bff` and `/api` | 1 |
| `web-backend` | Backend-for-frontend: sign-in, browser sessions, and data shaped for the web pages | 1 |
| `core-api` | Core API: business rules, database and Gemini | 1 |
| `auth-service` | Supabase Auth: accounts, passwords and tokens | 1 |
| `database` | PostgreSQL 17, with separate schemas and database users for `auth-service` and our app | 1 |
| `redis` | Browser sessions from step 1, job queue from step 3 | 1 |
| `meal-plan-worker` | Runs meal plan jobs | 3 |
| `recipe-search` | MCP server that searches TheMealDB. Called by `core-api` | 6 |

`web-backend`, `core-api` and `meal-plan-worker` use the same image with different commands. A short-lived `setup` container, also from that image, prepares the database and the signing key, and exits before `auth-service` and `core-api` start.

The brief lists three containers: frontend, backend and database. Here the backend is `web-backend`, `core-api` and `meal-plan-worker`, supported by `auth-service` and Redis. The README explains why.

Everything uses one address, `http://localhost:8080`, so no CORS setup is needed. The React app calls only `/bff`. The brief's `/api` endpoints stay available for direct use with a token. `auth-service` can't be reached from outside Docker.

### What the BFF does for each page

| Page | BFF work | Step |
|---|---|---|
| Any | Returns the signed-in user and public settings in one call | 1 |
| Generate, Saved recipes | Passes requests through | 2 |
| Meal plans | Returns the plan list together with any job in progress | 3 |
| Meal plan | Returns the week as 7 days, each with its 3 meals and, since step 7, its total calories | 3 |
| Stats | Passes the request through | 4 |

Each feature spec adds its operations to the BFF contract.

### Technology

- **Accounts:** Supabase Auth, `supabase/gotrue:v2.200.0`. See decision 0012.
- **Backend:** Python 3.13, FastAPI with uvicorn, httpx2, PyJWT with cryptography, redis-py, import-linter, google-genai, RQ, mcp, SQLAlchemy 2 (synchronous) with psycopg 3, Alembic, `uv`, ruff, mypy, pytest
- **Frontend:** Node 24, TypeScript in strict mode, React with react-dom, Vite with its React plugin, React Router, TanStack Query, `openapi-typescript` with `openapi-fetch`, CSS Modules, the bundled font Young Serif, ESLint with its TypeScript, React hooks and accessibility plugins, Prettier, Vitest and React Testing Library with jsdom (decision 0013), npm
- **Web server:** the official nginx image
- **Quality tools:** Playwright, Schemathesis and Gitleaks. See decision 0010.
- **Development aid, optional:** Graphify, a local map of the code. See decision 0007.
- Use current stable library versions and commit the lockfiles.

### Repository layout

```
AGENTS.md  README.md  compose.yaml  compose.test.yaml  compose.images.yaml  .env.example  .gitleaks.toml  .pre-commit-config.yaml
backend/   app/{api,bff,worker,setup,recipe_tools,domain,db,ai,shared}/  migrations/  tests/  Dockerfile  pyproject.toml  uv.lock
frontend/  src/  tests/  e2e/  Dockerfile  nginx.conf  package.json  package-lock.json
docs/      specs/  tasks/  api/{openapi,bff.openapi}.yaml  decisions/
scripts/   checks that CI runs against the running containers
.github/workflows/ci.yml
```

## Data model

Our tables are in the schema `app`. Each step's migration creates only the tables that step needs, so step 1 has none. Feature specs give the full columns.

| Table | Holds | Belongs to | Step |
|---|---|---|---|
| `recipes` | Saved recipes with dietary tags, inspiration links, estimated calories and a photo | user | 2 |
| `recipe_ingredients` | Ingredient name and quantity, in order | recipe | 2 |
| `generation_jobs` | Status, input and result of a plan request | user | 3 |
| `meal_plans` | A saved 7-day plan | user | 3 |
| `meal_plan_entries` | One meal: day, meal type, short description, estimated calories, optional link to a recipe | meal plan | 3 |
| `ratings` | Stars and comment, at most one per recipe | recipe | 4 |

Accounts belong to Supabase Auth, in the schema `auth`. Tables marked "user" have a `user_id` column with the ID from the access token, and no foreign key to the `auth` schema. Browser sessions are in Redis.

## Rules for every step

- **GEN-01** Every ID is a UUID. Every timestamp is stored and returned in UTC.
- **GEN-02** Users see and change only their own data. Asking for another user's item returns `404`, the same as an item that doesn't exist.
- **GEN-03** Every endpoint needs a signed-in user unless its contract marks it public with `security: []`. The core API takes a bearer token, and the BFF takes the session cookie.
- **GEN-04** Every error uses the `Error` shape in the contract: a stable `code`, a readable `message`, and `fields` for validation problems. This includes FastAPI's own validation errors, unknown `/api` and `/bff` paths and unexpected failures. Responses never contain stack traces, SQL or secrets.
- **GEN-05** List endpoints take `page` (from 1) and `page_size` (default 20, maximum 100) and return `items`, `page`, `page_size` and `total`, newest first.
- **GEN-06** All Gemini calls go through one interface with two implementations: real and sample. Without a `GEMINI_API_KEY`, the app uses the sample one, and signed-in pages show a notice that recipes are sample data. Tests and CI always use the sample.
- **GEN-07** No database transaction stays open while waiting for Gemini.
- **GEN-08** Logs never contain passwords, session tokens, access or refresh tokens, or API keys.
- **GEN-09** Changes to our schema are made only through Alembic migrations. Supabase Auth manages its own schema.
- **GEN-10** Pages work from 360 px wide, can be used by keyboard, and have labelled form fields. Every request shows a loading state and a readable error.
- **GEN-11** `app/bff` imports only `app/shared` from this codebase, and `app/shared` has no database, Gemini or business code. An import-linter rule in CI enforces this. The `web-backend` container gets no database password, signing key or Gemini key.
- **GEN-12** `web-backend` and `core-api` keep nothing in memory that another copy would need. Shared state goes in PostgreSQL or Redis.
- **GEN-13** The BFF passes on the core API's error status and body unchanged. If the core API or Supabase Auth can't be reached, it returns `503` with `service_unavailable`.

### Keeping Gemini use low

*The step 2, 3 and 5 specs turn these into requirements.*

- **Reuse:** save the full recipe when a planned meal is opened, and cache identical requests in Redis for 24 hours, with a "Generate again" button.
- **Limit:** a daily limit for each user, lower for the demo account.
- **Keep requests small:** short prompts, at most three recipes at a time, and a capped answer length.
- **Retry carefully:** at most two retries for temporary failures, and none when the quota is used up.
- **Measure:** log tokens, response time and cache hits for each call, but not the user's input.

### Error codes

| Status | Code | When |
|---|---|---|
| 401 | `not_authenticated` | No valid session or token |
| 401 | `invalid_credentials` | Wrong email or password |
| 403 | `origin_mismatch` | Request to the BFF came from another website |
| 404 | `not_found` | Unknown item or path, or someone else's item |
| 404 | `demo_disabled` | The demo account is turned off |
| 405 | `method_not_allowed` | Wrong HTTP method |
| 409 | `email_taken` | Email is already registered, or reserved for the demo |
| 409 | `recipe_in_use` | Recipe is used in a meal plan |
| 409 | `job_in_progress` | A meal plan is already being generated |
| 422 | `validation_error` | Input is invalid |
| 429 | `daily_limit_reached` | The user reached their daily generation limit |
| 500 | `internal_error` | Unexpected failure |
| 502 | `ai_invalid_response` | Gemini's answer was unusable |
| 503 | `ai_unavailable` | Gemini is down or over its quota |
| 503 | `service_unavailable` | A service that the request needs can't be reached: the database, Redis, Supabase Auth or the core API |
| 504 | `ai_timeout` | Gemini took too long |

## API contracts

The contracts lead, and the code follows: `docs/api/openapi.yaml` for the core API, and `docs/api/bff.openapi.yaml` for the BFF. Each operation has an `x-spec-status`:

- `ready`: built, or being built in the current task.
- `draft`: not built yet. The task that builds an operation changes its status to `ready`, once its feature spec is approved.

A backend contract test compares each running app's OpenAPI document with its file:

1. Every `ready` operation exists in the app, and the app has no operation that isn't `ready`. While a step is being built, the test keeps a list of operations not built yet, which is empty when the step ends. The documentation pages are excluded.
2. These match for each operation: `operationId`, parameters (name, location, required), whether it needs sign-in, status codes, and the property names, types, enums and required lists of request and response bodies.
3. The files don't list `405`, `500` or unknown paths for each operation, because they apply everywhere. The same goes for `503` with `service_unavailable`, except on the operations that list it.
4. References are resolved first. Titles, descriptions, examples and order are ignored. `type: [string, "null"]` and `anyOf` with `null` count as equal.

The frontend's API types are generated from the BFF contract. CI regenerates them and fails if the committed copy differs.

## Build order

| Step | Contents | Spec |
|---|---|---|
| 1 | Project setup, CI, database, BFF, login | `01-setup-and-auth.md` |
| 2 | Generate, save, view and delete recipes | `02-recipes.md` |
| 3 | Weekly plans with the queue | `03-meal-plans.md` |
| 4 | Ratings and stats | `04-ratings-and-stats.md` |
| 5 | Polish, published images and final README | `05-polish.md` |
| 6 | Recipe search over MCP, built before the final polish | `06-recipe-search.md` |
| 7 | Text box for wishes, calories, photos, and forms that keep their values, after the final review | `07-recipe-extras.md` |

For each step, the spec is reviewed, marked `Approved` and merged before its code is written. The spec is then split into small tasks in `docs/tasks/`, which the coding agent does one per session. Each task has its own branch and pull request, which the user reviews and merges before the next task starts. A change in behaviour starts with a change to the spec.

## Checks before each merge

GitHub Actions runs these on every pull request and every push to `main`. The first four run at the same time, and the last two start only if those pass.

| Job | What it checks |
|---|---|
| `secrets` | Gitleaks finds no secrets in the Git history |
| `backend` | Lint, formatting, types and import rules. Tests against real PostgreSQL, Redis and Supabase Auth, including the contract tests |
| `frontend` | Lint, formatting and types. The React unit tests pass, and the app builds |
| `contracts` | Both contracts are valid, and the generated frontend types are up to date |
| `app` | All containers build and start. `/api/health` and `/bff/health` on `http://localhost:8080` return `200`. Schemathesis and Playwright find no problems |
| `scale` | Login works with two copies each of `web-backend` and `core-api` |
| `ci-passed` | Every job above succeeded. This is the one check that `main` requires |

CI uses sample mode, so it needs no Gemini key.

## Delivery

*Built in step 5. See `05-polish.md`.*

- After CI passes on `main`, the backend and frontend images are published to GitHub's container registry, tagged with the commit.
- A version tag such as `v1.0.0` publishes images with that version and creates a GitHub release.
- The README shows how to run the published images without building them.
- Nothing is deployed to a live server. See decision 0011.

Real Gemini calls are checked by hand before steps 2 and 3 are merged.
