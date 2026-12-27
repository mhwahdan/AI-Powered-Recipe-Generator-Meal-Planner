# Recipe Generator and Meal Planner

[![CI](https://github.com/mhwahdan/AI-Powered-Recipe-Generator-Meal-Planner/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/mhwahdan/AI-Powered-Recipe-Generator-Meal-Planner/actions/workflows/ci.yml?query=branch%3Amain)

A web app where users enter ingredients or dietary preferences to generate recipes and weekly meal plans with Google's Gemini API, then save, view, rate and delete them. The app runs locally with Docker Compose and keeps data in PostgreSQL and Redis across restarts.

What works today:

- Register, sign in, sign out and use the one-click demo account (`demo@example.com`), backed by Supabase Auth and Redis browser sessions.
- Protected web pages with a shared header, sign-out and a sample-mode notice when no Gemini key is set.
- Core API bearer-token checks (`GET /api/me`), health checks (`GET /api/health`, `GET /bff/health`), public config (`GET /api/config`) and interactive API documentation.
- Automated tests, contract checks, secret scanning and CI.

Next steps add recipes, weekly meal plans, ratings and statistics (see [docs/specs/00-overview.md](docs/specs/00-overview.md)).

## Getting started

Docker (with Docker Compose) is the only thing you need to install. No `.env` file is needed.

Start the app from the repository root:

```sh
docker compose up --build
```

Open `http://localhost:8080` and click **Try the demo account** to sign in without registering, or create an account on `/register`.

When `GEMINI_API_KEY` is empty (the default), the app runs in sample mode: signed-in pages show a sample-mode notice, and once recipe features are added they will return fixed sample data instead of calling Gemini.

Stop the app while keeping all accounts and sessions:

```sh
docker compose down
```

Delete all data for good (this removes the `db_data`, `auth_key` and `redis_data` volumes permanently):

```sh
docker compose down -v
```

If port `8080` is already in use, set `APP_PORT` to a free port in a `.env` file (for example `APP_PORT=8081`) or in your shell before running `docker compose up --build`, then open `http://localhost:<APP_PORT>`.

## Settings

Copy [`.env.example`](.env.example) to `.env` to override any defaults for Docker Compose, and never commit `.env` (it is ignored by Git).

| Variable | Default | Purpose |
|---|---|---|
| `APP_PORT` | `8080` | Host port published by `frontend` (and default target for `npm run dev`) |
| `POSTGRES_USER` | `postgres` | PostgreSQL administrator username (`db`, `setup`) |
| `POSTGRES_PASSWORD` | `local-dev-postgres-password` | PostgreSQL administrator password (`db`, `setup`) |
| `POSTGRES_DB` | `meal_planner` | PostgreSQL database name (`db`, `setup`, `api`, `auth`) |
| `APP_DB_PASSWORD` | `local-dev-app-db-password` | Password for the `app` database role (`setup`, `api`) |
| `AUTH_DB_PASSWORD` | `local-dev-auth-db-password` | Password for the `auth_service` database role (`setup`, `auth`). Use only letters, digits, `-` and `_` because Compose puts it directly in `auth`'s `DATABASE_URL` |
| `GEMINI_API_KEY` | *(empty)* | Gemini API key (`api` only). Empty enables sample mode |
| `COOKIE_SECURE` | `false` | Adds the `Secure` flag to the session cookie (`bff`). Set to `true` when served over HTTPS |
| `DEMO_ACCOUNT_ENABLED` | `true` | Turns the demo account and `POST /bff/auth/demo` on or off (`bff`) |
| `DEMO_PASSWORD` | `local-dev-demo-password` | Password `bff` uses for `demo@example.com` (8 characters to 72 UTF-8 bytes) |

See [`.env.example`](.env.example) for internal service URLs, database connection overrides and test port settings.

The default passwords are for local use only. Changing some values after the first start requires extra steps:

- `POSTGRES_USER`, `POSTGRES_PASSWORD` and `POSTGRES_DB` are applied by PostgreSQL only when the `db_data` volume is first created. Changing them afterwards breaks `setup` until you update PostgreSQL yourself or delete all data with `docker compose down -v`.
- `APP_DB_PASSWORD` and `AUTH_DB_PASSWORD` are updated in PostgreSQL by `setup` (`ALTER ROLE`) when you run `docker compose up` again.
- `DEMO_PASSWORD` cannot simply be changed after the first demo sign-in (or `demo_token` run), because `bff` does not update the password stored in Supabase Auth. Changing it makes demo sign-in fail with `500` until the demo account is removed or you reset the volumes with `docker compose down -v`.

## How it's built

```mermaid
flowchart LR
  browser["Browser"] -->|":8080"| frontend

  subgraph web["web network"]
    frontend["frontend (nginx)"]
    bff["bff (FastAPI)"]
    redis["redis (sessions)"]
  end

  subgraph shared["web and data networks"]
    api["api (FastAPI)"]
    auth["auth (Supabase Auth)"]
  end

  subgraph data["data network"]
    db["db (PostgreSQL 17)"]
    setup["setup (one-off)"]
  end

  frontend -->|"/bff"| bff
  frontend -->|"/api"| api
  bff --> api
  bff --> auth
  bff --> redis
  api -->|"JWKS"| auth
  api --> db
  auth --> db
  setup -.->|"roles, key, migrations"| db
```

`compose.yaml` runs more than three containers (frontend, backend, database) for clear separation of concerns:

- `bff` is a backend-for-frontend (same backend image as `api`) that handles browser cookies, Redis sessions and page-shaped responses, keeping those concerns out of the core `api` so direct token clients work cleanly and both services can scale ([decision 0008](docs/decisions/0008-backend-for-frontend.md), [decision 0002](docs/decisions/0002-one-codebase-api-and-worker.md)).
- `auth` runs unmodified Supabase Auth (`supabase/gotrue:v2.200.0`) for accounts, password hashing and ES256 token signing so we do not write or maintain auth code ([decision 0012](docs/decisions/0012-supabase-auth.md)). It is not reachable from outside Docker.
- `redis` stores server-side browser sessions so the browser never receives access or refresh tokens and multiple `bff` copies share sessions; it will also hold the meal-plan job queue later ([decision 0005](docs/decisions/0005-server-side-sessions.md), [decision 0003](docs/decisions/0003-redis-and-rq-for-jobs.md)).
- `setup` is a short-lived container that creates the isolated database roles and schemas, generates the ES256 signing key in `auth_key`, runs Alembic migrations and exits before `auth` and `api` start ([decision 0012](docs/decisions/0012-supabase-auth.md)).

`frontend` (nginx) serves the React app and forwards `/bff` and `/api` on one origin. Splitting the `web` and `data` networks keeps `frontend` and `bff` unable to reach PostgreSQL.

## API

Interactive OpenAPI documentation is available when the app is running:

- Core API: `http://localhost:8080/api/docs` (contract: [docs/api/openapi.yaml](docs/api/openapi.yaml))
- BFF: `http://localhost:8080/bff/docs` (contract: [docs/api/bff.openapi.yaml](docs/api/bff.openapi.yaml))

The React app calls only `/bff` with a session cookie. To call `/api` directly, print a demo access token from the running `bff` container (`docker compose exec bff python -m app.bff.demo_token`) and pass it as a `Bearer` token. Each access token is valid for 10 minutes (`GOTRUE_JWT_EXP=600`).

Unix shell:

```sh
TOKEN="$(docker compose exec -T bff python -m app.bff.demo_token | tr -d '\r\n')"
curl -sS -H "Authorization: Bearer $TOKEN" http://localhost:8080/api/me
```

Windows PowerShell (use `curl.exe`, because in PowerShell 5.1 `curl` is an alias for `Invoke-WebRequest`):

```powershell
$token = (docker compose exec -T bff python -m app.bff.demo_token | Out-String).Trim()
curl.exe -sS -H "Authorization: Bearer $token" http://localhost:8080/api/me
```

## Data

PostgreSQL (`db`, volume `db_data`) is split into two isolated schemas created by `setup`:

- `app` (owned by role `app`): our application schema, managed only through Alembic migrations ([backend/migrations/](backend/migrations/)).
- `auth` (owned by role `auth_service`): managed by Supabase Auth for accounts and refresh tokens. Our code never reads or writes `auth`, and the `app` role has no access to it.

Browser sessions live in Redis (`redis_data`), stored under a SHA-256 hash of the session token. Step 1 creates only the `app` schema and an empty initial migration; our own tables come with recipes (see [docs/specs/00-overview.md](docs/specs/00-overview.md)).

## Gemini

The Gemini integration comes with recipes, and until then the app makes no calls to Gemini.

## Tests and checks

### Backend checks and tests

Requires Docker and `uv` (which manages Python 3.13). Run static checks from `backend/`:

```sh
uv sync --locked
uv run ruff check . ../scripts/check_scale.py
uv run ruff format --check . ../scripts/check_scale.py
uv run mypy . ../scripts/check_scale.py
uv run lint-imports
```

Run the backend tests against throwaway PostgreSQL, Redis and Supabase Auth containers from [`compose.test.yaml`](compose.test.yaml):

```sh
docker compose -f compose.test.yaml up -d --build --wait
uv run --directory backend pytest
docker compose -f compose.test.yaml down -v
```

### Frontend checks

Requires Node 24. From `frontend/`:

```sh
npm ci
npm run lint
npm run format:check
npm run typecheck
npm run build
```

### Browser test

Requires the app containers from [`compose.yaml`](compose.yaml) to be running, Node 24, and Playwright's Chromium browser. From `frontend/`:

```sh
npx playwright install chromium
npm run test:e2e
```

On Linux, use `npx playwright install --with-deps chromium` to install Chromium's system libraries too. If you changed `APP_PORT`, set `PLAYWRIGHT_BASE_URL` (for example `http://localhost:8081`).

### Contract checks and Schemathesis

To validate the OpenAPI contracts (requires `uv`) and check that generated frontend types match (requires Node 24):

```sh
uvx openapi-spec-validator==0.9.0 --schema 3.1 docs/api/openapi.yaml docs/api/bff.openapi.yaml
```

From `frontend/`:

```sh
npm run generate:api-types
```

**Warning:** Schemathesis sends generated requests against the running app and creates accounts during testing. Run it only against a throwaway database, and reset with `docker compose down -v` afterwards (see [`.github/workflows/ci.yml`](.github/workflows/ci.yml) for the exact flags).

### CI jobs

GitHub Actions ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) runs these jobs on every pull request and push to `main`, in sample mode:

- `secrets` — scans the full Git history with Gitleaks (`v8.30.1`) using [`.gitleaks.toml`](.gitleaks.toml).
- `backend` — runs ruff lint and formatting, mypy, import-linter and `pytest` against `compose.test.yaml`.
- `frontend` — runs ESLint, Prettier, TypeScript typecheck and the Vite production build.
- `contracts` — validates both OpenAPI 3.1 files and verifies `frontend/src/api/schema.ts` is up to date.
- `app` — starts `compose.yaml` without a `.env` file, verifies `setup` exited `0` and `/api/health` and `/bff/health` return `200`, then runs Playwright and Schemathesis.
- `scale` — starts `compose.yaml` with `--scale bff=2 --scale api=2` and runs [`scripts/check_scale.py`](scripts/check_scale.py).
- `ci-passed` — succeeds only if every job above succeeded.

### Install the commit hook

Requires `uv`. Run this once per clone so Gitleaks scans staged changes before every commit:

```sh
uvx pre-commit install
```

## Code map

Graphify is an optional local code map ([decision 0007](docs/decisions/0007-graphify-code-map.md)). Nothing in the app, its containers, tests or CI needs it.

```sh
uv tool install graphifyy
graphify extract . --code-only
graphify antigravity install
graphify hook install
```

The package name has a double `y`. `--code-only` runs locally without an API key, and `graphify-out/` is ignored by Git. The hook refreshes the map on commit and branch checkout; after `git pull`, run `graphify update .`. Review any changes made by `graphify antigravity install` before committing.

## How specs and AI were used

Decisions ([docs/decisions/](docs/decisions/)), specifications ([docs/specs/](docs/specs/)), OpenAPI contracts ([docs/api/](docs/api/)) and task lists ([docs/tasks/](docs/tasks/)) were written before the code. Claude wrote the specs with the owner's approval, Gemini through the Antigravity CLI writes the code under the rules in [AGENTS.md](AGENTS.md), and Claude reviews it. Each task is implemented on its own branch and pull request.

## Known limits

From [docs/specs/01-setup-and-auth.md](docs/specs/01-setup-and-auth.md):

- There is no limit on login attempts, email verification or password reset.
- Registration reveals whether an email already has an account. So does the time a failed login takes.
- Everyone using the demo account on one installation shares its data.
- After signing out, an access token copied from the server would still work in the core API for up to 10 minutes.
- Schemathesis sends no session cookie, so in CI it checks the BFF only without a signed-in user. Our own tests cover the signed-in answers.
