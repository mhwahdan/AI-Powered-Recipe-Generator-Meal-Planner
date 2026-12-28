# Step 1 tasks: project setup and login

These tasks split `docs/specs/01-setup-and-auth.md` into small pieces of work. The spec says what the app must do. This file says in what order to build it. If they disagree, stop and ask.

## How to use this file

- Do one task per session, in order, then stop. Start only if the spec is `Approved` and every earlier task is ticked on `main`.
- **Builds** lists the requirements the task implements. *(part)* means a later task finishes that requirement.
- **Proves** lists the acceptance criteria that must pass by the end of the task.
- Leave the project working: every check that exists so far passes, not only the new ones.
- Tick the task when its "Done when" list is true. Leave a task unticked if anything is missing, and say what.
- Each task has its own branch and its own pull request into `main`, following the Git rules in `AGENTS.md`. The tick is part of that pull request. The user merges it before the next task starts.

**Prompt for each session:** `Do task 1.02 in docs/tasks/step-1.md and open its pull request, then stop.`

## Progress

**Foundations**
- [x] 1.01 Repository files and secret scanning
- [x] 1.02 Two empty backend apps with shared error handling
- [x] 1.03 Contract test
- [x] 1.04 First CI jobs

**Core API and Supabase Auth**
- [x] 1.05 Database access and migrations
- [x] 1.06 Health and config
- [x] 1.07 Check access tokens
- [x] 1.08 The setup command
- [x] 1.09 Run Supabase Auth

**BFF**
- [x] 1.10 Redis sessions, clients and health
- [x] 1.11 Register and sign in
- [x] 1.12 Bootstrap and token renewal
- [x] 1.13 Replace a session and sign out
- [x] 1.14 Demo account

**Containers and pages**
- [x] 1.15 Remaining backend containers
- [x] 1.16 Frontend project and container
- [x] 1.17 Login and register pages
- [x] 1.18 Protected pages, header and sign-out

**Whole-app checks**
- [x] 1.19 Browser test
- [x] 1.20 CI for the running app
- [x] 1.21 README and final check

---

## 1.01 Repository files and secret scanning

**Builds:** SET-13 *(part)*, SET-11 *(part)*
**Proves:** AC-SET-11, checked by the user

- Add `.gitignore`, covering `.env`, `graphify-out/`, Python and Node build output, virtual environments, test reports and editor files.
- Add `.gitleaks.toml` with the rule from SET-13, and `.pre-commit-config.yaml` with a pinned Gitleaks version.
- Add an "Install the commit hook" line to `README.md`.

**Done when**
- `uvx pre-commit run --all-files` passes.
- You have given the user the command to install the hook, and the steps of AC-SET-11 to try.

## 1.02 Two empty backend apps with shared error handling

**Builds:** SET-08, GEN-04, GEN-11
**Proves:** AC-SET-06

- Create the `backend` project with `uv`, in the overview's folder layout. Add only the dependencies this task needs.
- Create two FastAPI apps, `app/api/main.py` and `app/bff/main.py`, with no endpoints except their documentation pages.
- Put the `Error` shape and error handlers in `app/shared`, and use them in both apps.
- Set up ruff, mypy, pytest and the import-linter rule from GEN-11.

**Done when**
- Tests cover an unknown path, a wrong method and an unexpected exception in both apps.
- From `backend`, these pass: `uv run ruff check .`, `uv run ruff format --check .`, `uv run mypy .`, `uv run lint-imports` and `uv run pytest`.

## 1.03 Contract test

**Builds:** the rules under "API contracts" in the overview
**Proves:** nothing yet. Task 1.14 finishes AC-SET-05

- Write a test that compares each app's OpenAPI document with its contract, following the overview's rules.
- Give the test a list named `NOT_BUILT_YET`, holding the `ready` operations that don't exist yet. At first that is all of them. The test fails if a listed operation exists, or if an unlisted one is missing.
- Test the comparison itself with small made-up documents: one matching pair, and one pair for each kind of difference.

Each later task that adds an operation removes it from the list. Never add one back.

**Done when**
- The contract test passes, and each kind of difference makes the comparison fail.

## 1.04 First CI jobs

**Builds:** SET-09 *(part)*, SET-13 *(part)*
**Proves:** nothing yet. Task 1.20 finishes AC-SET-07

- Add `.github/workflows/ci.yml` with the jobs `secrets`, `backend`, `contracts` and `ci-passed`, following SET-09.
- `contracts` checks that both files are valid OpenAPI. Task 1.16 adds the check on generated types.
- `secrets` runs the same pinned Gitleaks version as the commit hook, on the full history.

**Done when**
- The workflow file is valid, and each job's commands pass when run locally.
- `ci-passed` succeeds on this task's pull request.
- You have reminded the user to do "Steps for the user" in the spec before merging it.

## 1.05 Database access and migrations

**Builds:** GEN-09, and "Data" in the spec
**Proves:** nothing yet

- Add the database settings and SQLAlchemy setup, with our tables in the schema `app`.
- Add Alembic with an empty first migration.
- Add `compose.test.yaml` with PostgreSQL 17 and Redis for tests. Use ports that won't clash with a local install, and no volumes. Use it in the `backend` CI job too.
- Tests use a separate database, and each test starts clean.

**Done when**
- Tests show that migrations run on an empty database, can be undone, and match the models.
- `docker compose -f compose.test.yaml up -d --wait` followed by `uv run pytest` passes.

## 1.06 Health and config

**Builds:** SET-05 *(part)*, SET-06
**Proves:** AC-SET-04
**Operations:** `getHealth`, `getConfig`

- Add both endpoints to the core API.
- `getHealth` gives up quickly when the database doesn't answer, instead of hanging.

**Done when**
- Tests cover a working and an unreachable database, and config with and without a key.

## 1.07 Check access tokens

**Builds:** API-01, API-02, API-03, API-04 *(part)*
**Proves:** AC-API-01, AC-API-02, AC-API-03
**Operations:** `getCurrentUser`

- Add the check that requires an access token by default, with one list of public endpoints.
- Add the store of public keys that API-02 describes, then `/api/me`.
- Tests create their own key pair and a small stand-in for the public key address. Supabase Auth isn't needed yet.

**Done when**
- The listed criteria pass, and a test shows that every core API route outside the public list returns `401` without a token.

## 1.08 The setup command

**Builds:** SET-02, AUTH-02
**Proves:** AC-SET-13

- Add the command `python -m app.setup`, which does the three things in SET-02.
- Pass passwords and names to PostgreSQL safely, not by joining strings.

**Done when**
- The listed criterion passes against a real PostgreSQL.
- Running it never prints the key or a password.

## 1.09 Run Supabase Auth

**Builds:** AUTH-01, AUTH-03, SET-03 *(part)*
**Proves:** AC-API-05

- Add one `backend/Dockerfile` for `setup`, `core-api` and `web-backend`. The image doesn't run as root by default. Only `setup` may, because it must hand the key file to user 1000.
- Add `compose.yaml` with `database`, `setup` and `auth-service`, using the settings in AUTH-03, health checks and start order, and the volumes `db_data` and `auth_key`.
- Add `setup` and `auth-service` to `compose.test.yaml`, where `auth-service` may publish a port for the tests.

**Done when**
- `docker compose up --build --wait` works from empty volumes and again after `docker compose down`.
- The listed criterion passes.

## 1.10 Redis sessions, clients and health

**Builds:** SET-05, BFF-05 *(part)*, GEN-13
**Proves:** AC-SET-03
**Operations:** `getBffHealth`

- Add the BFF settings, and a session store that creates, reads, updates and deletes sessions in Redis as BFF-05 describes.
- Add one client for the core API and one for Supabase Auth, with the time limits in SET-07. All calls go through them.
- Add `getBffHealth`.

**Done when**
- Tests with a real Redis show that a session expires after 7 days, that updating it doesn't extend it, and that only the hashed session token is stored.
- Tests show that core API errors pass through unchanged, and that `503` is returned when either service can't be reached.

## 1.11 Register and sign in

**Builds:** BFF-01, BFF-02, BFF-03, BFF-04, BFF-05, BFF-06, BFF-07, BFF-11
**Proves:** AC-BFF-01, AC-BFF-02, AC-BFF-03, AC-BFF-04, AC-BFF-05, AC-BFF-06, AC-BFF-12
**Operations:** `bffRegister`, `bffLogin`

- Add the `Origin` check for every request that changes data.
- Add the translation of errors from Supabase Auth, in one place.
- Add both endpoints.

**Done when**
- The listed criteria pass.

## 1.12 Bootstrap and token renewal

**Builds:** BFF-08, BFF-12
**Proves:** AC-BFF-07, AC-BFF-08, AC-BFF-09
**Operations:** `getBootstrap`

- Add token renewal in one place, so that later endpoints get it without extra work. Always save the new refresh token.
- Add `getBootstrap`.

**Done when**
- The listed criteria pass, and a test shows that a core API `401` causes one renewal and one retry, never more.

## 1.13 Replace a session and sign out

**Builds:** BFF-09, BFF-10, API-04
**Proves:** AC-BFF-10, AC-BFF-11, AC-API-04
**Operations:** `bffLogout`

- Add `bffLogout`, then make every way of signing in replace a valid existing session.
- Add the BFF's own list of public endpoints, and extend the test of protected routes to both apps.

**Done when**
- The listed criteria pass.

## 1.14 Demo account

**Builds:** BFF-13, BFF-14
**Proves:** AC-BFF-13, AC-BFF-14, AC-SET-05
**Operations:** `bffLoginDemo`

- Add the endpoint, refuse the demo email on the normal pages, and add the demo token command.

**Done when**
- The listed criteria pass. `NOT_BUILT_YET` is empty and has been removed from the contract test.

## 1.15 Remaining backend containers

**Builds:** SET-03 *(part)*, SET-04, SET-16
**Proves:** nothing yet

- Add `redis`, `core-api` and `web-backend` to `compose.yaml`, with health checks, start order and the volume `redis_data`. Publish no ports.
- Add the two networks in SET-16.
- Give each container only the settings the spec lists for it.
- Complete `.env.example`.

**Done when**
- `docker compose up --build --wait` works without a `.env` file, and `setup` exits successfully.
- Both health endpoints answer from inside their containers, and the demo token command prints a token that `/api/me` accepts.
- `docker compose config` shows that `web-backend` has no database password, signing key or Gemini key.

## 1.16 Frontend project and container

**Builds:** SET-01, SET-03, SET-07
**Proves:** AC-SET-14. Task 1.20 finishes AC-SET-01

- Create the `frontend` project with the tools in the overview, and one placeholder page.
- Generate the API types from the BFF contract, and add a typed client that shows errors in one consistent way.
- Add the Dockerfile and `nginx.conf`, and add `frontend` to `compose.yaml` as the only service with a published port.
- Make `npm run dev` forward `/bff` and `/api` to the running containers without changing the `Host` header.
- Add the `frontend` CI job, and add the check on generated types to `contracts`.

**Done when**
- Lint, formatting, type checks and the build pass.
- With the containers running, `http://localhost:8080` shows the page, any made-up path outside `/api` and `/bff` also shows it, and both health endpoints return `200` through port 8080.
- The checks in AC-SET-14 hold.

## 1.17 Login and register pages

**Builds:** UI-01, UI-02, UI-07, UI-08
**Proves:** AC-UI-04, AC-UI-05

- Load `/bff/bootstrap` once at startup, and show loading and error states while it runs or fails.
- Build both pages with labelled fields and the error behaviour in the spec. Use a plain, readable style with shared colours and spacing.
- After signing in, go to `/`, which can stay a placeholder.

**Done when**
- The listed criteria pass in the running app, including the demo button.

## 1.18 Protected pages, header and sign-out

**Builds:** UI-03, UI-04, UI-05, UI-06
**Proves:** AC-UI-02, AC-UI-03, AC-UI-06

- Protect every page except `/login` and `/register`, with a safe return address.
- Add the header, sign-out, the welcome page, and the sample data notice from GEN-06.
- Handle `not_authenticated` in one place.

**Done when**
- The listed criteria pass in the running app.

## 1.19 Browser test

**Builds:** SET-15 *(part)*
**Proves:** AC-UI-01

- Set up Playwright in `frontend/e2e` with Chromium, and write the one test in AC-UI-01.
- Find elements by their role or label. Don't use fixed waits.

**Done when**
- The test passes three times in a row against freshly built containers.

## 1.20 CI for the running app

**Builds:** SET-09, SET-12, SET-13, SET-14, SET-15
**Proves:** AC-SET-01, AC-SET-07, AC-SET-10, AC-SET-12

- Add the `app` job: build and start the containers, check health, then run Schemathesis and Playwright.
- Add the `scale` job.
- Make `ci-passed` depend on every job. When a job fails, keep the container logs, and the Playwright trace if there is one.
- If Schemathesis finds a real problem, fix the code. If the contract itself looks wrong, stop and ask.

**Done when**
- The commands of both jobs pass locally.
- `ci-passed` succeeds on this task's pull request, with the new jobs included.

## 1.21 README and final check

**Builds:** SET-10, SET-11
**Proves:** AC-SET-02, AC-SET-08, AC-SET-09

- Complete the README with everything in SET-10, the "Code map" section in SET-11, the Schemathesis warning in SET-14, and the spec's known limits.
- Follow the README from a fresh clone.
- Report every requirement and acceptance criterion in the spec, with the test or check that covers it.

**Done when**
- The report has no gaps, or lists them plainly.
- You have asked the user to confirm that `main` is protected, as described in "Steps for the user" in the spec.
