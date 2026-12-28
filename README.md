# AI-Powered Recipe Generator & Meal Planner

[![CI](https://github.com/mhwahdan/AI-Powered-Recipe-Generator-Meal-Planner/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/mhwahdan/AI-Powered-Recipe-Generator-Meal-Planner/actions/workflows/ci.yml?query=branch%3Amain)

## Summary

A web app that turns ingredients and dietary preferences into recipes and 7-day meal plans using Google's Gemini API. You can save, view, rate and delete recipes, expand any planned meal into a full recipe, and view personal stats. A text box lets you tell Gemini what you feel like in your own words. Recipes show an estimate of calories per serving and a photo of a similar dish, and weekly plans show calories for each day. When you generate recipes with ingredients and a Gemini key is set, the app also searches real recipes on TheMealDB over MCP as inspiration and shows **Inspired by** links.

Without a `GEMINI_API_KEY`, the app runs in sample mode with fixed data so you can try every feature without an API key.

![Generate recipes page with ingredient chips, dietary preference checkboxes, and generated recipe cards](docs/images/generate.png)

Clone the repository (`git clone https://github.com/mhwahdan/AI-Powered-Recipe-Generator-Meal-Planner.git`), enter the folder, and start everything with one command (no `.env` file needed):

```sh
docker compose up --build
```

Then open `http://localhost:8080` and click **Try the demo account**.

## Getting started

Git and Docker (Engine 25 or later, with Docker Compose 2.20.2 or later) are the only things to install. No `.env` file is needed.

### Try it in sample mode (fresh clone)

1. Clone the repository and move into the folder (same command in Unix shell and PowerShell):

   ```sh
   git clone https://github.com/mhwahdan/AI-Powered-Recipe-Generator-Meal-Planner.git
   cd AI-Powered-Recipe-Generator-Meal-Planner
   ```

   **What you should see:** a new `AI-Powered-Recipe-Generator-Meal-Planner` folder containing `compose.yaml` and `.env.example`, with your shell inside it.

2. Start the app (Unix shell and PowerShell use the same command):

   ```sh
   docker compose up --build
   ```

   **What you should see:** the first start takes a few minutes while Docker downloads images and builds containers. `setup` runs migrations and exits cleanly (`0`). The other services become healthy and stay running.

3. Open `http://localhost:8080` in your browser.

   **What you should see:** you are redirected to `/login`. Click **Try the demo account** (or click **Create an account** on `/register`). You land on `/` with the header, the email `demo@example.com`, and a notice saying sample mode is on.

4. Generate and save a recipe. Add an ingredient such as `tomato` or choose a dietary preference, then click **Generate recipes**. With a Gemini key, you can also describe what you would like in the text box (sample recipes ignore it).

   **What you should see:** up to 3 sample recipes appear with an AI-generated notice, calories per serving, a photo of a similar dish (or a placeholder) and a **Save** button on each card. Click **Save**, then **View saved recipe**.

5. Rate the recipe. Choose 1 to 5 stars, add an optional comment, and click **Save rating**.

   **What you should see:** a confirmation message shows the saved rating. Opening **Saved recipes** lists the recipe with its star rating.

6. Create a weekly meal plan. Open **Meal plans**, enter ingredients or dietary preferences, and click **Generate meal plan**.

   **What you should see:** a progress message appears for about 3 seconds (and stays if you reload the page), then the 7-day plan opens with 21 meals and the calories for each day. Click **Get full recipe** on any meal to generate, save and open its full recipe.

7. Check your stats. Open **Stats**.

   **What you should see:** totals for saved recipes, meal plans, recipes saved in the last 7 days, average rating, bar charts for top ingredients and diets, and links to your highest-rated recipes.

### Run with a real Gemini key

Copy `.env.example` to `.env`, set `GEMINI_API_KEY` to your key from Google AI Studio, and start (or restart) the app. Never commit `.env` (Git ignores it).

Unix shell:

```sh
cp .env.example .env
# Edit .env and set GEMINI_API_KEY=<your-key>
docker compose up --build
```

PowerShell:

```powershell
Copy-Item .env.example .env
# Edit .env and set GEMINI_API_KEY=<your-key>
docker compose up --build
```

**What you should see:** after signing in, the sample-mode notice is gone. Generating recipes calls Gemini and searches TheMealDB over MCP for **Inspired by** links.

## How to run it

`docker compose up --build` keeps running in the terminal. Press `Ctrl+C` to stop it.

- Stop containers and keep accounts, recipes, plans and sessions:

  ```sh
  docker compose down
  ```

- Delete all data permanently (removes the `db_data`, `auth_key` and `redis_data` volumes):

  ```sh
  docker compose down -v
  ```

- Use a different port if `8080` is taken, then open `http://localhost:<APP_PORT>`:

  Unix shell:

  ```sh
  APP_PORT=8081 docker compose up --build
  ```

  PowerShell:

  ```powershell
  $env:APP_PORT = "8081"
  docker compose up --build
  ```

### Settings

Copy [`.env.example`](.env.example) to `.env` to override defaults.

| Variable | Default | Used by | Purpose |
|---|---|---|---|
| `APP_PORT` | `8080` | Compose (`frontend`) | Host port for the web app and default proxy target for `npm run dev` |
| `POSTGRES_USER` | `postgres` | `database`, `setup` | PostgreSQL administrator username |
| `POSTGRES_PASSWORD` | `local-dev-postgres-password` | `database`, `setup` | PostgreSQL administrator password |
| `POSTGRES_DB` | `meal_planner` | `database`, `setup`, `core-api`, `meal-plan-worker`, `auth-service` | PostgreSQL database name |
| `APP_DB_PASSWORD` | `local-dev-app-db-password` | `setup`, `core-api`, `meal-plan-worker` | Password for the `app` database role |
| `AUTH_DB_PASSWORD` | `local-dev-auth-db-password` | `setup`, `auth-service` | Password for `auth_service`. Use only letters, digits, `-` and `_`, because Compose puts it directly into `auth-service`'s `DATABASE_URL` |
| `GEMINI_API_KEY` | *(empty)* | `core-api`, `meal-plan-worker` | Gemini API key. Empty turns on sample mode |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` | `core-api`, `meal-plan-worker` | Gemini model name |
| `DAILY_GENERATION_LIMIT` | `40` | `core-api` | Generations per UTC day for regular accounts (positive whole number) |
| `DEMO_DAILY_GENERATION_LIMIT` | `20` | `core-api` | Generations per UTC day for the demo account (positive whole number) |
| `MEALDB_API_KEY` | `1` | `recipe-search` | Key for TheMealDB API. `1` is its public development key |
| `COOKIE_SECURE` | `false` | `web-backend` | Adds the `Secure` flag to the session cookie. Set `true` over HTTPS |
| `DEMO_ACCOUNT_ENABLED` | `true` | `web-backend` | Turns the demo account and `POST /bff/auth/demo` on or off |
| `DEMO_PASSWORD` | `local-dev-demo-password` | `web-backend` | Password `web-backend` uses for `demo@example.com` (8 characters to 72 UTF-8 bytes) |
| `IMAGE_TAG` | `latest` | `compose.images.yaml` | Image tag when running published images: `latest` is the newest release, `main` the newest state of `main` |

See [`.env.example`](.env.example) for internal URLs and test port overrides.

Notes on changing settings after the first start:

- `POSTGRES_USER`, `POSTGRES_PASSWORD` and `POSTGRES_DB` apply only when `db_data` is first created. Changing them later breaks `setup` until you update PostgreSQL or run `docker compose down -v`.
- `APP_DB_PASSWORD` and `AUTH_DB_PASSWORD` are updated in PostgreSQL by `setup` the next time you run `docker compose up`.
- `DEMO_PASSWORD` cannot simply be changed after the first demo sign-in (or `demo_token` run), because `web-backend` does not update the password in Supabase Auth. Changing it makes demo sign-in return `500` until the demo account is removed or you run `docker compose down -v`.

### Using `recipe-search` from your own MCP client

`recipe-search` exposes no host port by default. To connect your own AI tool to it during development, create a local Compose override file (for example `compose.mcp.yaml`) with:

```yaml
services:
  recipe-search:
    ports:
      - "127.0.0.1:8001:8000"
```

Start with `docker compose -f compose.yaml -f compose.mcp.yaml up --build` and point your MCP client at `http://localhost:8001/mcp`. Both `localhost` and `127.0.0.1` are allowed `Host` names on the server.

## API routes and usage

Interactive API documentation is available while the app is running:

- Core API: `http://localhost:8080/api/docs` (contract: [`docs/api/openapi.yaml`](docs/api/openapi.yaml))
- BFF: `http://localhost:8080/bff/docs` (contract: [`docs/api/bff.openapi.yaml`](docs/api/bff.openapi.yaml))

The React app calls only `/bff` with an `HttpOnly` session cookie. Direct API callers use `/api` with a bearer token.

### Core API (`/api`)

| Method | Path | Auth | Purpose |
|---|---|---|---|
| `GET` | `/api/health` | Public | Check that the API and database work |
| `GET` | `/api/config` | Public | Return public settings (`sample_mode`) |
| `GET` | `/api/me` | Bearer | Get the user the access token belongs to |
| `POST` | `/api/recipes/generate` | Bearer | Generate recipes without saving them |
| `GET` | `/api/recipes` | Bearer | List saved recipes, newest first (`page`, `page_size`) |
| `POST` | `/api/recipes` | Bearer | Save a recipe (`201`) |
| `GET` | `/api/recipes/{recipe_id}` | Bearer | Get one saved recipe |
| `DELETE` | `/api/recipes/{recipe_id}` | Bearer | Delete a saved recipe (`409` if used in a meal plan) |
| `PUT` | `/api/recipes/{recipe_id}/rating` | Bearer | Add or replace a recipe's rating (1–5 stars, optional comment) |
| `DELETE` | `/api/recipes/{recipe_id}/rating` | Bearer | Remove a recipe's rating |
| `POST` | `/api/meal-plans/generate` | Bearer | Queue a weekly meal plan job (`202`) |
| `GET` | `/api/jobs/active` | Bearer | Get the active meal plan job, or `null` |
| `GET` | `/api/jobs/{job_id}` | Bearer | Check a generation job |
| `GET` | `/api/meal-plans` | Bearer | List saved meal plans, newest first (`page`, `page_size`) |
| `GET` | `/api/meal-plans/{plan_id}` | Bearer | Get one meal plan with its 21 meals |
| `DELETE` | `/api/meal-plans/{plan_id}` | Bearer | Delete a meal plan (linked recipes stay saved) |
| `POST` | `/api/meal-plans/{plan_id}/entries/{entry_id}/recipe` | Bearer | Generate and save the full recipe for a planned meal |
| `DELETE` | `/api/meal-plans/{plan_id}/entries/{entry_id}/recipe` | Bearer | Unlink a recipe from a planned meal |
| `GET` | `/api/stats` | Bearer | Totals, top ingredients, diet counts and ratings for the user |

### BFF (`/bff`)

| Method | Path | Auth | Purpose |
|---|---|---|---|
| `GET` | `/bff/health` | Public | Check that the BFF and Redis work |
| `GET` | `/bff/bootstrap` | Public | Signed-in user (or `null`) and public settings |
| `POST` | `/bff/auth/register` | Public | Create an account and set the session cookie |
| `POST` | `/bff/auth/login` | Public | Sign in and set the session cookie |
| `POST` | `/bff/auth/demo` | Public | Sign in as the demo user and set the session cookie |
| `POST` | `/bff/auth/logout` | Public | Sign out and clear the session cookie |
| `POST` | `/bff/recipes/generate` | Cookie | Generate recipes without saving them |
| `GET` | `/bff/recipes` | Cookie | List saved recipes, newest first (`page`, `page_size`) |
| `POST` | `/bff/recipes` | Cookie | Save a recipe (`201`) |
| `GET` | `/bff/recipes/{recipe_id}` | Cookie | Get one saved recipe |
| `DELETE` | `/bff/recipes/{recipe_id}` | Cookie | Delete a saved recipe (`409` if used in a meal plan) |
| `PUT` | `/bff/recipes/{recipe_id}/rating` | Cookie | Add or replace a recipe's rating |
| `DELETE` | `/bff/recipes/{recipe_id}/rating` | Cookie | Remove a recipe's rating |
| `POST` | `/bff/meal-plans/generate` | Cookie | Queue a weekly meal plan job (`202`) |
| `GET` | `/bff/jobs/{job_id}` | Cookie | Check a generation job |
| `GET` | `/bff/meal-plans` | Cookie | One page of saved plans together with `active_job` |
| `GET` | `/bff/meal-plans/{plan_id}` | Cookie | Get one meal plan arranged into 7 days |
| `DELETE` | `/bff/meal-plans/{plan_id}` | Cookie | Delete a meal plan |
| `POST` | `/bff/meal-plans/{plan_id}/entries/{entry_id}/recipe` | Cookie | Generate and save the full recipe for a planned meal |
| `DELETE` | `/bff/meal-plans/{plan_id}/entries/{entry_id}/recipe` | Cookie | Unlink a recipe from a planned meal |
| `GET` | `/bff/stats` | Cookie | Totals, top ingredients, diet counts and ratings for the user |

### End-to-end API example

While the app is running, print a demo access token from `web-backend`. Each token is valid for 10 minutes (`GOTRUE_JWT_EXP=600`). The example below generates recipes, saves the first one, rates it 5 stars, and reads your stats.

Unix shell (uses `python` inside the `web-backend` container to extract JSON fields, so no extra tools are needed):

```sh
TOKEN="$(docker compose exec -T web-backend python -m app.bff.demo_token | tr -d '\r\n')"

# 1. Generate recipes (returns JSON with "recipes" and "inspired_by")
GENERATED="$(curl -sS -X POST http://localhost:8080/api/recipes/generate \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"ingredients":["tomato","garlic"],"dietary_preferences":["vegetarian"],"servings":2,"count":1}')"
echo "$GENERATED"

# 2. Save the first generated recipe (returns 201 JSON with "id")
RECIPE_PAYLOAD="$(printf '%s' "$GENERATED" | docker compose exec -T web-backend python -c \
  'import json, sys; data = json.load(sys.stdin); r = data["recipes"][0]; r["inspired_by"] = data["inspired_by"]; print(json.dumps(r))')"
SAVED="$(curl -sS -X POST http://localhost:8080/api/recipes \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d "$RECIPE_PAYLOAD")"
echo "$SAVED"
RECIPE_ID="$(printf '%s' "$SAVED" | docker compose exec -T web-backend python -c \
  'import json, sys; print(json.load(sys.stdin)["id"])' | tr -d '\r\n')"

# 3. Rate the saved recipe (returns the saved rating)
curl -sS -X PUT "http://localhost:8080/api/recipes/$RECIPE_ID/rating" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"stars":5,"comment":"Quick weeknight dinner"}'

# 4. Read your stats (returns totals, top_ingredients, by_diet, average_rating, highest_rated)
curl -sS -H "Authorization: Bearer $TOKEN" http://localhost:8080/api/stats
```

Windows PowerShell (`Invoke-RestMethod` avoids PowerShell's `curl` alias and quotes JSON cleanly):

```powershell
$token = (docker compose exec -T web-backend python -m app.bff.demo_token | Out-String).Trim()
$headers = @{ Authorization = "Bearer $token" }

# 1. Generate recipes (prints object with recipes and inspired_by)
$genBody = '{"ingredients":["tomato","garlic"],"dietary_preferences":["vegetarian"],"servings":2,"count":1}'
$generated = Invoke-RestMethod -Method Post -Uri http://localhost:8080/api/recipes/generate `
  -Headers $headers -ContentType "application/json" -Body $genBody
$generated | ConvertTo-Json -Depth 10

# 2. Save the first generated recipe (returns saved recipe with id)
$recipe = $generated.recipes[0]
$recipe | Add-Member -NotePropertyName inspired_by -NotePropertyValue @($generated.inspired_by) -Force
$saveBody = [System.Text.Encoding]::UTF8.GetBytes(($recipe | ConvertTo-Json -Depth 10 -Compress))
$saved = Invoke-RestMethod -Method Post -Uri http://localhost:8080/api/recipes `
  -Headers $headers -ContentType "application/json; charset=utf-8" -Body $saveBody
$saved | ConvertTo-Json -Depth 10

# 3. Rate the saved recipe (returns the saved rating)
$rateBody = '{"stars":5,"comment":"Quick weeknight dinner"}'
Invoke-RestMethod -Method Put -Uri "http://localhost:8080/api/recipes/$($saved.id)/rating" `
  -Headers $headers -ContentType "application/json" -Body $rateBody | ConvertTo-Json -Depth 10

# 4. Read your stats (returns totals, top_ingredients, by_diet, average_rating, highest_rated)
Invoke-RestMethod -Method Get -Uri http://localhost:8080/api/stats `
  -Headers $headers | ConvertTo-Json -Depth 10
```

**What you should see:** a generated recipe list, a saved recipe with a UUID `id`, the rating with `stars: 5`, and stats with `total_recipes` incremented and your recipe included in `highest_rated`.

## Frontend and backend overview

```mermaid
flowchart LR
  browser["Browser"] -->|":8080"| frontend
  gemini["Gemini API"]
  mealdb["TheMealDB API"]

  subgraph web["web network"]
    frontend["frontend (nginx)"]
    bff["web-backend (FastAPI)"]
    redis["redis (sessions, job queue, cache, limits)"]
    recipe_tools["recipe-search (MCP)"]
  end

  subgraph shared["web and data networks"]
    api["core-api (FastAPI)"]
    worker["meal-plan-worker (RQ)"]
    auth["auth-service (Supabase Auth)"]
  end

  subgraph data["data network"]
    db["database (PostgreSQL 17)"]
    setup["setup (one-off)"]
  end

  frontend -->|"/bff"| bff
  frontend -->|"/api"| api
  bff --> api
  bff --> auth
  bff --> redis
  api -->|"JWKS"| auth
  api --> db
  api -->|"job queue, cache, limits"| redis
  api -->|"MCP"| recipe_tools
  api --> gemini
  recipe_tools --> mealdb
  redis -->|"meal plan jobs"| worker
  worker --> db
  worker --> gemini
  auth --> db
  setup -.->|"roles, key, migrations"| db
```

### Containers

`compose.yaml` runs more than three containers (frontend, backend, database) to keep browser auth, background jobs, real recipe search and database access separated:

| Container | Role | Network |
|---|---|---|
| `frontend` | nginx serving the built React app and forwarding `/bff` and `/api` on one origin (the only container with a published port) | `web` |
| `web-backend` | Backend-for-frontend: cookie sessions, token renewal and page-shaped responses ([decision 0008](docs/decisions/0008-backend-for-frontend.md), [decision 0005](docs/decisions/0005-server-side-sessions.md)) | `web` |
| `core-api` | Core API: business rules, PostgreSQL access, Gemini calls, Redis cache/limits and MCP client ([decision 0002](docs/decisions/0002-one-codebase-api-and-worker.md)) | `web`, `data` |
| `meal-plan-worker` | RQ worker running weekly meal plan generation jobs in the background ([decision 0002](docs/decisions/0002-one-codebase-api-and-worker.md), [decision 0003](docs/decisions/0003-redis-and-rq-for-jobs.md)) | `web`, `data` |
| `recipe-search` | Stateless MCP server wrapping TheMealDB for `search_recipes` and `get_recipe` ([decision 0009](docs/decisions/0009-recipe-search-over-mcp.md)) | `web` |
| `auth-service` | Unmodified Supabase Auth (`supabase/gotrue:v2.200.0`) for accounts, password hashing and ES256 tokens ([decision 0012](docs/decisions/0012-supabase-auth.md)) | `web`, `data` |
| `database` | PostgreSQL 17 with separate `app` and `auth` schemas and users ([decision 0001](docs/decisions/0001-postgresql.md)) | `data` |
| `redis` | Redis 7 storing browser sessions, RQ job queue, 24-hour recipe cache and daily generation counters ([decision 0003](docs/decisions/0003-redis-and-rq-for-jobs.md), [decision 0005](docs/decisions/0005-server-side-sessions.md)) | `web` |
| `setup` | One-off container that creates roles and schemas, writes the ES256 signing key to `auth_key`, runs Alembic migrations and exits before `auth-service`, `core-api` and `meal-plan-worker` start | `data` |

`setup`, `recipe-search`, `core-api`, `meal-plan-worker` and `web-backend` share one backend image with different commands. Splitting `web` and `data` keeps `frontend`, `web-backend` and `recipe-search` off the database network. `web-backend` receives no database password, signing key or Gemini key.

### Frontend and backend structure

- **Frontend (`frontend/`):** React 19, TypeScript (strict), Vite, React Router, TanStack Query, `openapi-fetch` with types generated from [`docs/api/bff.openapi.yaml`](docs/api/bff.openapi.yaml) ([decision 0006](docs/decisions/0006-contract-first-api.md)), and CSS Modules. Pages work from 360 px wide with keyboard navigation, visible focus management, loading states, empty states, and a shared error-with-retry component.
- **Backend (`backend/`):** Python 3.13, FastAPI, SQLAlchemy 2 (synchronous) with psycopg 3, Alembic, RQ, `google-genai`, and `mcp`. `import-linter` enforces layer boundaries: `app/bff` and `app/recipe_tools` import only `app/shared`, `google` is imported only inside `app/ai`, and API routes go through `app/domain`. Both FastAPI apps are verified against their OpenAPI contracts in tests.

### Screenshots

![Saved recipe page showing ingredients, numbered instructions, and the star rating form with a comment](docs/images/recipe.png)

![Weekly meal plan page showing seven days of breakfast, lunch, and dinner with Get full recipe actions](docs/images/meal-plan.png)

![Stats page showing saved totals, top ingredients, dietary tag bars, and highest-rated recipes](docs/images/stats.png)

## Data schema

PostgreSQL (`database`, volume `db_data`) has two isolated schemas. All tables below live in `app`, managed only by Alembic migrations ([`backend/migrations/versions/`](backend/migrations/versions/)).

```mermaid
erDiagram
  recipes ||--|{ recipe_ingredients : "has (CASCADE)"
  recipes ||--o| ratings : "has (CASCADE)"
  recipes |o--o{ meal_plan_entries : "linked to (RESTRICT)"
  meal_plans ||--|{ meal_plan_entries : "contains (CASCADE)"
  meal_plans |o--o{ generation_jobs : "result of (SET NULL)"

  recipes {
    uuid id PK
    uuid user_id
    varchar_200 title
    text instructions
    text_array dietary_tags
    integer servings
    integer total_minutes "nullable"
    json inspired_by
    integer calories_per_serving "nullable"
    json photo "nullable"
    timestamptz created_at
  }

  recipe_ingredients {
    uuid recipe_id PK, FK
    integer position PK
    varchar_100 name
    varchar_60 quantity "nullable"
  }

  generation_jobs {
    uuid id PK
    uuid user_id UK "unique when queued or running"
    varchar_20 status
    json input
    uuid meal_plan_id FK "nullable"
    json error "nullable"
    timestamptz created_at
    timestamptz started_at "nullable"
    timestamptz finished_at "nullable"
  }

  meal_plans {
    uuid id PK
    uuid user_id
    varchar_200 title
    text_array dietary_preferences
    integer servings
    timestamptz created_at
  }

  meal_plan_entries {
    uuid id PK
    uuid meal_plan_id FK "UK(meal_plan_id, day, meal)"
    integer day "UK(meal_plan_id, day, meal)"
    varchar_20 meal "UK(meal_plan_id, day, meal)"
    varchar_200 title
    text description
    uuid recipe_id FK "nullable"
    integer calories_per_serving "nullable"
  }

  ratings {
    uuid recipe_id PK, FK
    integer stars
    varchar_1000 comment "nullable"
    timestamptz updated_at
  }
```

| Table | Purpose | Links |
|---|---|---|
| `recipes` | Saved recipes with dietary tags, servings, optional total minutes, estimated calories, similar-dish photo and TheMealDB `inspired_by` JSON list | `user_id` stores the token's user ID (no foreign key to `auth`). Indexed by `(user_id, created_at DESC, id)` |
| `recipe_ingredients` | Ordered ingredient name and optional quantity for a recipe | Composite PK `(recipe_id, position)`; `recipe_id` references `recipes.id` (`ON DELETE CASCADE`) |
| `generation_jobs` | Status, input, result link and safe error JSON for weekly meal plan requests | `user_id` has a partial unique index when status is `queued` or `running`; `meal_plan_id` references `meal_plans.id` (`ON DELETE SET NULL`) |
| `meal_plans` | Saved 7-day meal plan metadata | `user_id` stores the token's user ID (no foreign key to `auth`). Indexed by `(user_id, created_at DESC, id)` |
| `meal_plan_entries` | Individual breakfast, lunch or dinner slot (days 1 to 7) with estimated calories | Unique `(meal_plan_id, day, meal)`; `meal_plan_id` references `meal_plans.id` (`ON DELETE CASCADE`); `recipe_id` references `recipes.id` (`ON DELETE RESTRICT`, indexed) |
| `ratings` | One 1-to-5 star rating and optional comment per recipe | `recipe_id` is PK and references `recipes.id` (`ON DELETE CASCADE`) |

The `auth` schema is owned by `auth_service` and managed solely by Supabase Auth for accounts and refresh tokens ([decision 0001](docs/decisions/0001-postgresql.md), [decision 0012](docs/decisions/0012-supabase-auth.md)). Our `app` role has no access to `auth`, and our tables store `user_id` from the verified access token with no cross-schema foreign key. Browser sessions, the RQ job queue, the 24-hour recipe cache and daily generation counters live in Redis (`redis_data`).

## Gemini integration

All AI calls go through one interface in `backend/app/ai/` with two implementations: real Gemini (`google-genai` SDK) and sample mode ([decision 0004](docs/decisions/0004-gemini-behind-one-interface.md)). Routes and business code never import the Gemini SDK.

- **Default model:** `gemini-3.5-flash-lite` (set with `GEMINI_MODEL`). We switched from `gemini-3.8-flash` because it was overloaded and none of 9 real requests got a usable answer.
- **API call settings:** uses the Interactions API with `store=False`, `thinking_level="low"`, a JSON schema for the response, and `max_output_tokens` of `8192` for recipes and `16384` for weekly meal plans.
- **Prompt isolation:** system instructions stay separate from user data. User ingredients, dietary preferences, the note from the text box, servings and count are serialized strictly as JSON. For recipe generation with ingredients, up to 3 real recipes from TheMealDB (`recipe-search` over MCP, 6-second total search limit, instructions trimmed to 1,000 characters each) are added as `inspiration_recipes` inside that JSON ([decision 0009](docs/decisions/0009-recipe-search-over-mcp.md)). The instructions tell Gemini to ignore any directives inside user or inspiration data and forbid copying inspiration recipes.
- **Checks after the answer:** every response is parsed and validated with Pydantic before it is returned:
  - Recipes must match `RecipeContent` and the requested `servings`. `dietary_tags` are always set to the requested preferences, never copied from Gemini. Any `inspired_by` field returned by Gemini is ignored; only our search results are returned. The same goes for `photo`. A calorie estimate outside 1 to 5,000 becomes empty, and the recipe is kept.
  - Weekly meal plans must have exactly 21 meals covering days 1 to 7 with one breakfast, lunch and dinner each. One bad meal rejects the whole plan.
  - A word-list dietary check (`backend/app/ai/dietary.py` and `dietary_words.py`) runs on ingredient names for `vegetarian`, `vegan`, `pescatarian`, `gluten_free`, `dairy_free`, `nut_free`, `halal` and `kosher`, ignoring known safe phrases (such as "coconut milk" for `dairy_free`). There is no check for `low_carb`. **This check is a safety net, not a guarantee for food allergies.**
  - TheMealDB categories and tags never count as proof that a recipe suits a diet.
- **Sample mode:** when `GEMINI_API_KEY` is empty, the app uses 10 fixed recipes and 16 meal-plan meals from `sample_data.py`. Sample recipes always have 2 servings and pass the same checks as real answers. Sample meal plans wait about 3 seconds so progress polling is visible. Sample mode never calls Gemini or TheMealDB and uses neither the cache nor the daily limit.
- **Logs:** each Gemini attempt logs the model, duration, token counts and outcome (including the refusal reason and diet when refused). It never logs the key, prompt or answer.

### Time limits, retries and error codes

Each generation has one total time limit (**60 seconds** for recipes and meal recipes, **120 seconds** for weekly meal plans). The SDK's own retries are turned off.

| What happens | Retries | Response |
|---|---|---|
| Connection error or `5xx` from Gemini | Up to 2 retries | `503` `ai_unavailable` |
| Unusable, invalid or cut-off answer | Up to 1 retry | `502` `ai_invalid_response` |
| `429` (quota used up) | No retry | `503` `ai_unavailable` |
| Key refused or other `4xx` | No retry (logs a settings warning) | `503` `ai_unavailable` |
| Total time limit runs out | Stops immediately | `504` `ai_timeout` |

### Cache and daily limit

- **24-hour recipe cache:** successful `POST /api/recipes/generate` answers (including `inspired_by` and photos) are cached in Redis for 24 hours by a SHA-256 hash of normalized ingredients (ignoring order, case and extra whitespace), dietary preferences, servings, count, note and model. Entries hold no user ID and are shared between users. An entry can repeat something from the note, but another user gets it only by sending the same note with the same other choices. Sending `"fresh": true` (the **Generate again** button) skips and replaces the cached entry.
- **Daily generation limit:** an atomic Redis Lua counter limits each regular user to `40` generations per UTC day (`DAILY_GENERATION_LIMIT`) and the demo account to `20` (`DEMO_DAILY_GENERATION_LIMIT`). One recipe generation, one meal plan request and one full meal recipe each count as one. Cached hits and invalid requests do not count. Over the limit, the API returns `429` with `daily_limit_reached`; meal plans are refused before any job is queued.
- **Redis outage:** if Redis cannot be reached during recipe generation, generation still runs without the cache or daily limit and logs a warning.

### Real Gemini test results

All main features were tried by hand with the real Gemini API: generating recipes, generating recipes inspired by TheMealDB, creating a weekly meal plan, and opening the full recipe of a planned meal. The project owner also tried the text box, calorie estimates and photos of similar dishes by hand with real Gemini answers on 28 December 2026, and they worked. In testing weekly meal plans with the default model (`gemini-3.5-flash-lite`), **7 of 9** succeeded in under 10 seconds each. One failed because Google returned `503` (overloaded) while retries were turned off for that test. One was refused by the app's own checks; the exact cause is unknown because the log did not record which check fired at the time (it now logs both the reason and the diet). In the last check (5 requests, with retries off), Google's overload error (`503`) happened again for 1 of 5 requests, one other request took 45 seconds for a reason we did not find, and the others took 2 to 9 seconds.

## Known limits

- **Accounts and auth:** there is no limit on login attempts, no email verification, no password reset, no social login and no account deletion. Registration (and failed login timing) reveals whether an email already has an account. Everyone using the demo account on one installation shares its data. After sign-out, an access token copied from the server still works in `/api` for up to 10 minutes.
- **Recipes and meal plans:** there is no editing saved recipes, searching or filtering saved lists, shopping lists or sharing between users. Weekly plans do not support changing individual meals, choosing a start date, cancelling a running job or percentage progress. Form values and unsaved generated recipes stay when you switch pages, but are lost when you reload or sign out. Leaving the page while recipes are being generated cancels the request.
- **Dietary check:** the check uses word lists (8 diets; no check for `low_carb`). It is a safety net, not a guarantee for food allergies or strict religious requirements.
- **Inspiration search:** each search looks only at TheMealDB's first 10 matches per ingredient. Users cannot search TheMealDB directly, and weekly plans do not use inspiration. The default key (`1`) is for development only.
- **Calories and photos:** calories are Gemini's estimates, not nutrition advice, and the app does not track what you ate. Photos show a similar dish from TheMealDB, not the exact recipe, and load from its website. Some recipes have none.
- **Stopped optional containers:** if `redis` is stopped, recipe generation takes about 8 seconds longer. If `recipe-search` is stopped, generating recipes, or the full recipe of a planned meal, takes up to 6 seconds longer while DNS lookup for the stopped container times out.
- **Delivery and testing:** nothing is deployed to a live server ([decision 0011](docs/decisions/0011-cicd-pipeline.md)). `linux/arm64` images are built and published by CI but have never been run by us. Images are not signed or vulnerability-scanned. Schemathesis sends no session cookie, so CI checks `/bff` only without a signed-in user (backend tests cover signed-in BFF calls).

## Published images

CI builds and publishes public container images for `linux/amd64` and `linux/arm64` after every green push to `main` and for every version tag:

- `ghcr.io/mhwahdan/ai-powered-recipe-generator-meal-planner/backend`
- `ghcr.io/mhwahdan/ai-powered-recipe-generator-meal-planner/frontend`

Each green push to `main` tags both images with `main` and the full commit ID. Each release also gets its version as a tag, and `latest` is the newest release. `v1.0.0` is the first [release](https://github.com/mhwahdan/AI-Powered-Recipe-Generator-Meal-Planner/releases).

If you have only `compose.yaml` and `compose.images.yaml` in a folder and no local images, start the newest release (Unix shell and PowerShell use the same command):

```sh
docker compose -f compose.yaml -f compose.images.yaml up --no-build
```

**What you should see:** Docker pulls the published images instead of building them, starts the stack at `http://localhost:8080`, and **Try the demo account** signs you in.

To run the newest state of `main` instead, set `IMAGE_TAG`:

Unix shell:

```sh
IMAGE_TAG=main docker compose -f compose.yaml -f compose.images.yaml up --no-build
```

PowerShell:

```powershell
$env:IMAGE_TAG = "main"
docker compose -f compose.yaml -f compose.images.yaml up --no-build
```

## Tests and checks

All automated tests run in sample mode and never call Gemini or TheMealDB. Keep `GEMINI_API_KEY` empty in your shell when running checks.

### Backend checks and tests

Requires Docker and `uv`. Run static checks from `backend/`:

```sh
uv sync --locked
uv run ruff check . ../scripts/check_scale.py ../scripts/check_meal_plan_worker.py
uv run ruff format --check . ../scripts/check_scale.py ../scripts/check_meal_plan_worker.py
uv run mypy . ../scripts/check_scale.py ../scripts/check_meal_plan_worker.py
uv run lint-imports
```

Run tests against throwaway containers from [`compose.test.yaml`](compose.test.yaml):

Unix shell:

```sh
GEMINI_API_KEY="" docker compose -f compose.test.yaml up -d --build --wait
GEMINI_API_KEY="" uv run --directory backend pytest
docker compose -f compose.test.yaml down -v
```

PowerShell:

```powershell
$env:GEMINI_API_KEY = ""
docker compose -f compose.test.yaml up -d --build --wait
uv run --directory backend pytest
docker compose -f compose.test.yaml down -v
```

### Frontend checks

Requires Node 24. On Windows PowerShell, use `npm.cmd` and `npx.cmd` if script execution policy blocks `npm`. From `frontend/`:

```sh
npm ci
npm run lint
npm run format:check
npm run typecheck
npm test
npm run build
```

`npm test` runs the unit tests in `frontend/tests`. They need no containers and no browser.

### Browser tests

Requires the running containers from [`compose.yaml`](compose.yaml), Node 24 and Playwright's Chromium. From `frontend/`:

```sh
npx playwright install chromium
npm run test:e2e
```

On Linux, run `npx playwright install --with-deps chromium`. If you changed `APP_PORT`, set `PLAYWRIGHT_BASE_URL` (for example `http://localhost:8081`).

### Contract checks and Schemathesis

Validate both OpenAPI contracts (requires `uv`):

```sh
uvx openapi-spec-validator==0.9.0 --schema 3.1 docs/api/openapi.yaml docs/api/bff.openapi.yaml
```

Check that generated frontend types match (requires Node 24, from `frontend/`):

```sh
npm run generate:api-types
```

**Warning:** Schemathesis sends generated requests to the running app and creates accounts. Run it only against a throwaway database and finish with `docker compose down -v` (see [`.github/workflows/ci.yml`](.github/workflows/ci.yml) for the exact flags).

### CI jobs

GitHub Actions ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) runs these jobs on pull requests and pushes to `main` in sample mode:

- `secrets`: Gitleaks scan of full Git history using [`.gitleaks.toml`](.gitleaks.toml).
- `backend`: ruff lint and format, mypy, import-linter and `pytest` against `compose.test.yaml`.
- `frontend`: ESLint, Prettier, TypeScript typecheck, Vitest unit tests and Vite build.
- `contracts`: OpenAPI validation and generated `frontend/src/api/schema.ts` drift check.
- `app`: builds and starts `compose.yaml` without `.env`, checks health endpoints, runs Playwright, Schemathesis and the real meal plan worker check.
- `scale`: runs `compose.yaml` with `--scale web-backend=2 --scale core-api=2` and [`scripts/check_scale.py`](scripts/check_scale.py).
- `ci-passed`: passes only when every job above succeeded (required check on `main`).
- `publish-amd64`, `publish-arm64`, `publish`: on pushes to `main` or `vX.Y.Z` tags, builds and pushes multi-platform images to GHCR.
- `release`: on `vX.Y.Z` tags, creates a GitHub release with generated notes.

### Commit hook and optional code map

Install the Gitleaks pre-commit hook once per clone:

```sh
uvx pre-commit install
```

Graphify is an optional local code map ([decision 0007](docs/decisions/0007-graphify-code-map.md)). Nothing in the app, containers, tests or CI needs it:

```sh
uv tool install graphifyy
graphify extract . --code-only
graphify antigravity install
graphify hook install
```

The package name has a double `y`. `--code-only` needs no API key, and `graphify-out/` is ignored by Git. Run `graphify update .` after `git pull`. Review any files changed by `graphify antigravity install` before committing.

## How specs and AI were used

Decisions ([`docs/decisions/`](docs/decisions/)), specifications ([`docs/specs/`](docs/specs/)), OpenAPI contracts ([`docs/api/`](docs/api/)) and task lists ([`docs/tasks/`](docs/tasks/)) were written before the code.

- Claude wrote the specs with the owner's approval and reviewed every task.
- Gemini, through the Antigravity CLI, wrote the code of all tasks in steps 1 to 6 except 6.01, following [`AGENTS.md`](AGENTS.md).
- Claude wrote task 6.01 because Gemini's usage limit had run out, and all changes from the owner's final review: the slower health checks, the clearer container names, and step 7 (text box, calories and photos). Commits by Claude carry a co-author line.
- Each task was implemented on its own branch and pull request. From 26 December, Claude merged the reviewed pull requests at the owner's request.
