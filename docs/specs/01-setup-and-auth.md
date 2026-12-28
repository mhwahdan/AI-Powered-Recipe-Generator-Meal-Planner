# 01: Project setup and login

**Status:** Approved
**Depends on:** `00-overview.md`, decisions 0005, 0008 and 0012
**Tasks:** `docs/tasks/step-1.md`
**Core API operations:** `getHealth`, `getConfig`, `getCurrentUser`
**BFF operations:** `getBffHealth`, `getBootstrap`, `bffRegister`, `bffLogin`, `bffLoginDemo`, `bffLogout`

## User stories

- As a reviewer, I start everything with one command and get in without creating an account.
- As a user, I register and sign in, so that my recipes and plans are mine.
- As a user, I stay signed in when I reload the page, and I can sign out.

## How login works

1. The browser sends the email and password to the BFF, which passes them to Supabase Auth.
2. Supabase Auth checks them and returns an access token and a refresh token.
3. The BFF stores both in a Redis session and gives the browser only a session cookie.
4. On later requests, the BFF finds the session, renews the access token if needed, and calls the core API with it.
5. The core API checks the token with Supabase Auth's public key. It never sees a password.

## Requirements: setup

- **SET-01** `docker compose up --build` on a fresh clone starts `frontend`, `web-backend`, `core-api`, `auth-service`, `database` and `redis`, with no `.env` file needed. The app is at `http://localhost:8080`. Only `frontend` publishes a port.
- **SET-02** A one-off `setup` container waits for a healthy database, does the following, then exits. It is safe to run again.
  1. Creates two database users and the schemas they own: `auth_service` with the schema `auth`, and `app` with the schema `app`. Each has its own schema as its `search_path`, and no access to the other's.
  2. Creates the signing key (AUTH-02) if it doesn't exist.
  3. Applies our Alembic migrations as `app`.
- **SET-03** `auth-service` and `core-api` start after `setup` succeeds. `web-backend` waits for healthy `auth-service`, `core-api` and `redis`, and `frontend` waits for a healthy `web-backend`. PostgreSQL data is in the volume `db_data`, the signing key in `auth_key`, and Redis uses append-only persistence in `redis_data`. Health checks run every 2 seconds while a container starts, then once a minute.
- **SET-04** Settings come from environment variables, read in one settings module per entry point. `.env.example` documents each one.

| Variable | Default | Used by | Purpose |
|---|---|---|---|
| `APP_PORT` | `8080` | Compose | Port on the user's computer |
| `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB` | local values set in `compose.yaml` | `database`, `setup` | Database administrator |
| `APP_DB_PASSWORD` | local value set in `compose.yaml` | `setup`, `core-api` | Password of the database user `app` |
| `AUTH_DB_PASSWORD` | local value set in `compose.yaml` | `setup`, `auth-service` | Password of the database user `auth_service` |
| `GEMINI_API_KEY` | empty | `core-api` | Empty means sample mode |
| `COOKIE_SECURE` | `false` | `web-backend` | Set to `true` when served over HTTPS |
| `DEMO_ACCOUNT_ENABLED` | `true` | `web-backend` | Turns the demo account on or off |
| `DEMO_PASSWORD` | local value set in `compose.yaml` | `web-backend` | Password of the demo account. Nobody needs to type it |

- **SET-05** `GET /api/health` returns `200` when the database answers, and `GET /bff/health` when Redis answers. Otherwise they return `503` with `service_unavailable`.
- **SET-06** `GET /api/config` returns `sample_mode`. It never returns the key itself.
- **SET-07** nginx forwards `/bff` and `/api` to their containers, and serves the React app for any other path, so reloading a page works. It never forwards to `auth-service`. It passes on the original `Host` header, including the port. Time limits grow outward to leave room for Gemini later: 100 seconds from the BFF to the core API, and 120 seconds in nginx. Calls to `auth-service` time out after 10 seconds, except fetching its public keys, which times out after 3 seconds.
- **SET-08** Interactive documentation is public at `/api/docs` and `/bff/docs`, using `/api/openapi.json` and `/bff/openapi.json`.
- **SET-09** `.github/workflows/ci.yml` has the jobs in the overview's "Checks before each merge", with those names, on pull requests and on pushes to `main`. `ci-passed` always runs, and fails if any other job failed, was cancelled or was skipped. The workflow has read-only permissions, uses no repository secrets, pins third-party actions to a commit, and cancels an older run when a pull request gets a new push. Publishing images is not part of this step.
- **SET-10** `README.md` has a short summary, how to start the app, how to run the tests, the settings above, how to call the core API directly with a demo token (BFF-14), and why there are more containers than the brief lists.
- **SET-11** Graphify is prepared as an optional development aid. `.gitignore` contains `graphify-out/`. The README has a short "Code map" section with these commands, and says nothing in the app needs them:

```
uv tool install graphifyy
graphify extract . --code-only
graphify antigravity install
graphify hook install
```

  The package name has a double `y`. The hook refreshes the map on commit and branch checkout. After `git pull`, run `graphify update .`. Don't run the two `install` commands yourself: the user runs them and reviews what they change.

- **SET-12** The app works with two copies each of `web-backend` and `core-api`, started with `docker compose up --scale web-backend=2 --scale core-api=2`. So these services have no fixed container name or published port.
- **SET-13** Gitleaks runs before each commit through a `pre-commit` hook, and in CI on the full Git history. Its version is pinned and the same in both. The README tells developers to run `uvx pre-commit install` once per clone. `.gitleaks.toml` keeps the default rules and adds one for Gemini's newer keys:

```toml
[extend]
useDefault = true

[[rules]]
id = "gemini-auth-key"
description = "Gemini API auth key"
regex = '''\bAQ\.[A-Za-z0-9_-]{20,}'''
keywords = ["aq."]
```

  If it flags something harmless, allow that one value with a comment saying why. Never exclude a whole folder or rule.

- **SET-14** CI runs Schemathesis against the running containers, once per contract, on operations where `x-spec-status` is `ready`. It uses a fixed seed and all default checks except `positive_data_acceptance`. For the core API it sends a demo token (BFF-14). The README warns that it creates accounts, so it should run only against a throwaway database.
- **SET-15** CI runs Playwright tests from `frontend/e2e` in Chromium against the running containers, in sample mode. When a test fails, CI keeps its trace as a download.
- **SET-16** Compose defines two networks. `web` connects `frontend`, `web-backend`, `core-api`, `auth-service` and `redis`. `data` connects `database`, `setup`, `auth-service` and `core-api`. So `frontend` and `web-backend` can't reach the database at all.

## Requirements: Supabase Auth

- **AUTH-01** The `auth-service` container runs `supabase/gotrue:v2.200.0`, unmodified and with no published port. Its health check calls `/health`.
- **AUTH-02** `setup` creates an ES256 key pair and writes the file `signing.env` to the volume `auth_key`. The file holds `GOTRUE_JWT_KEYS`, a JSON list with the one private key as a JWK, including `kid`, `alg`, `use` and `key_ops` of `sign` and `verify`. It also holds a random `GOTRUE_JWT_SECRET`, which the server requires but we don't use. The file is readable only by user 1000, which the image runs as. Only `setup` and `auth-service` mount the volume, and `auth-service` mounts it read-only.
- **AUTH-03** `auth-service` starts with `auth -c <path of signing.env>` and these settings:

| Setting | Value |
|---|---|
| `GOTRUE_DB_DRIVER` | `postgres` |
| `DATABASE_URL` | The database, as `auth_service` |
| `GOTRUE_API_HOST`, `PORT` | `0.0.0.0`, `9999` |
| `API_EXTERNAL_URL` | `http://auth-service:9999` |
| `GOTRUE_SITE_URL` | `http://localhost:8080` |
| `GOTRUE_JWT_ISSUER`, `GOTRUE_JWT_AUD` | `meal-planner-auth`, `authenticated` |
| `GOTRUE_JWT_EXP` | `600`, so access tokens last 10 minutes |
| `GOTRUE_SESSIONS_TIMEBOX` | `168h`, so a sign-in lasts 7 days |
| `GOTRUE_SECURITY_REFRESH_TOKEN_REUSE_INTERVAL` | `10` seconds |
| `GOTRUE_PASSWORD_MIN_LENGTH` | `8` |
| `GOTRUE_MAILER_AUTOCONFIRM` | `true`, because we send no email |
| `GOTRUE_EXTERNAL_PHONE_ENABLED` | `false` |

## Requirements: tokens in the core API

- **API-01** The core API accepts an access token only if it is signed with ES256 by a key that `auth-service` publishes at `/.well-known/jwks.json`, has not expired, has the issuer and audience in AUTH-03, and has a UUID as `sub`. Anything else returns `401` with `not_authenticated`. It never accepts HS256 or unsigned tokens.
- **API-02** Public keys are kept in memory and fetched again after 10 minutes, or when a token names an unknown key, but at most once every 10 seconds. If a fetch fails, known keys stay in use. With no known keys, the response is `503` with `service_unavailable`.
- **API-03** `GET /api/me` returns the ID and email from the token.
- **API-04** In both the core API and the BFF, endpoints need sign-in by default. Each lists its public ones in one place in the code.

## Requirements: sign-in and sessions in the BFF

- **BFF-01** For registration and login, the BFF trims and lowercases the email. Registration needs a valid email and a password of at least 8 characters and at most 72 bytes in UTF-8. The password is not trimmed and has no character-type rules. A malformed email at login gives the normal `invalid_credentials` answer without calling `auth-service`.
- **BFF-02** Registering calls `POST /signup`, signs the user in and returns `201`. An email already in use returns `409` with `email_taken`. If `auth-service` answers `500`, the BFF retries once, because two simultaneous sign-ups can cause that.
- **BFF-03** Login calls `POST /token?grant_type=password` and returns `200`. An unknown email and a wrong password give the same `401` response with `invalid_credentials`.
- **BFF-04** Errors from `auth-service` are translated by their `error_code`, and its own messages are never passed on:

| From `auth-service` | BFF response |
|---|---|
| `user_already_exists`, `email_exists` | `409` `email_taken` |
| `invalid_credentials` | `401` `invalid_credentials` |
| `weak_password` | `422` `validation_error` on `password` |
| `validation_failed` at registration | `422` `validation_error` on `email` |
| No answer, a timeout or any `5xx` | `503` `service_unavailable` |
| Anything else | `500` `internal_error`, with the code logged |

- **BFF-05** Each sign-in creates a session with a new random token of at least 32 bytes. Redis stores the user, both tokens and the access token's expiry under `session:<SHA-256 of the session token>`. The key expires 7 days after sign-in, and use does not extend it.
- **BFF-06** The browser gets the session token in a cookie named `session`: `HttpOnly`, `SameSite=Lax`, `Path=/bff`, valid for 7 days, and `Secure` when `COOKIE_SECURE` is `true`.
- **BFF-07** No response to the browser contains a password or a session, access or refresh token, apart from the cookie. Sign-in responses return only the user.
- **BFF-08** If the access token has under 30 seconds left, the BFF renews it with `POST /token?grant_type=refresh_token` before calling the core API, and saves both new tokens. If the core API still answers `401`, the BFF renews and retries once. If `auth-service` refuses the renewal with a `4xx` other than `429`, the BFF deletes the session, clears the cookie and returns `401` with `not_authenticated`. Any other failure leaves the session in place. A `429` gives `503` with `service_unavailable`.
- **BFF-09** Signing in while a valid session exists replaces it: the old one is ended as in BFF-10.
- **BFF-10** Logout deletes the session, clears the cookie and returns `204`. It also calls `POST /logout?scope=local` with the session's access token, renewed first if it has expired. That ends this sign-in only, and other devices stay signed in. If `auth-service` refuses or can't be reached, logout still succeeds. It returns `204` without a session too.
- **BFF-11** For `POST`, `PUT`, `PATCH` and `DELETE`, if the `Origin` header is present and its host and port differ from the `Host` header, the request is refused with `403` and `origin_mismatch`. A request without `Origin`, such as one from curl, is allowed.
- **BFF-12** `GET /bff/bootstrap` returns the user, `demo_account_enabled` and `sample_mode`. For a signed-in user it calls `GET /api/me`, so it proves that the whole chain works. With no session, or one that has ended, `user` is null and the status is still `200`.
- **BFF-13** `POST /bff/auth/demo` signs in as `demo@example.com` with `DEMO_PASSWORD`. If `auth-service` answers `invalid_credentials`, the BFF registers the account and signs in. When two first requests arrive together, both succeed. If the account exists with another password, because `DEMO_PASSWORD` was changed, the BFF returns `500` and logs the reason. When the demo account is off, the endpoint returns `404` with `demo_disabled`. The normal pages never accept this email, whether the demo is on or off: registering it returns `409` with `email_taken`, and login returns `401` with `invalid_credentials`.
- **BFF-14** `docker compose exec web-backend python -m app.bff.demo_token` prints an access token for the demo account, for trying the core API directly and for CI.

## Requirements: pages

- **UI-01** `/login` has email and password fields, a sign-in button, and a link to `/register`. If the demo account is on, it also has a **Try the demo account** button.
- **UI-02** `/register` has email and password fields and states the 8-character minimum. Errors from `fields` appear next to the matching input.
- **UI-03** Signed-out visitors to any other page go to `/login`, then return to that page after signing in. Only paths inside the app are accepted as a return address.
- **UI-04** Signed-in visitors to `/login` or `/register` go to `/`.
- **UI-05** Signed-in pages share a header with the app name, the user's email and a sign-out button. `/` shows a short welcome until step 2 replaces it. Don't add links to pages that don't exist yet.
- **UI-06** If any request returns `not_authenticated`, cached data is cleared and the user goes to `/login`. Signing out does the same.
- **UI-07** Buttons are disabled while their request is running, so a form can't be sent twice.
- **UI-08** The app calls `/bff/bootstrap` once when it loads, and never calls `/api`.

## Data

Step 1 has no tables of its own. It sets up the schema `app` and Alembic, with an empty first migration. Supabase Auth creates its own tables in the schema `auth`.

## Acceptance criteria

`[test]` means an automated backend test. `[ci]` means a CI job proves it. `[e2e]` means a Playwright test. `[manual]` means a check in the running app.

**Setup**

- **AC-SET-01** `[ci]` Given a fresh clone with no `.env`, when `docker compose up --build` runs, then `setup` succeeds, the other containers become healthy, and `/api/health` and `/bff/health` return `200` on port 8080. (SET-01, 02, 03, 05, AUTH-01, 03)
- **AC-SET-02** `[manual]` Given a signed-in user, when I run `docker compose down` then `docker compose up`, then I'm still signed in, and can sign in again after signing out. (SET-03)
- **AC-SET-03** `[test]` Given the database or Redis can't be reached, when the matching health endpoint is called, then the response is `503` with `service_unavailable`. (SET-05)
- **AC-SET-04** `[test]` Given a Gemini key is set, when config is requested, then `sample_mode` is false and the key is not in the response. Without a key, `sample_mode` is true. (SET-06)
- **AC-SET-05** `[test]` Given both running apps, when each OpenAPI document is compared with its contract, then there are no differences under the overview's rules.
- **AC-SET-06** `[test]` Given an unknown `/api` or `/bff` path, a wrong method, or an unexpected exception, then the response uses the `Error` shape and reveals no internal details. (GEN-04)
- **AC-SET-07** `[ci]` Given a pull request, when CI runs, then every check in the overview runs, and a failure in any of them makes `ci-passed` fail. An import from `app/bff` into database, Gemini or business code is such a failure. (SET-09, GEN-11)
- **AC-SET-08** `[manual]` Given only the README, when I follow it, then I can start the app, open both documentation pages, run the tests, call `/api/me` with a token, and find every setting. Reloading `/register` shows the page, not a 404. (SET-04, 07, 08, 10, BFF-14)
- **AC-SET-09** `[manual]` Given Graphify is installed, when I run the README's `extract` command without an API key, then `graphify-out/graph.json` is created and Git doesn't list it. (SET-11)
- **AC-SET-10** `[ci]` Given two copies each of `web-backend` and `core-api` are running, when a script signs in with the demo account and requests bootstrap 20 times, then every response is `200` with the demo user. (SET-12, GEN-12)
- **AC-SET-11** `[manual]` Given the commit hook is installed, when I try to commit a file with a made-up key of `AQ.` followed by 50 random letters and digits, then the commit is refused and the output hides the key. Remove the file afterwards. (SET-13)
- **AC-SET-12** `[ci]` Given the running containers, when Schemathesis runs on each contract, then it reports no server errors and no answers that break the contract. (SET-14)
- **AC-SET-13** `[test]` Given an empty database, when `setup` runs twice, then both runs succeed, the key file is unchanged by the second, and the database user `app` is refused when it reads the schema `auth`. (SET-02, AUTH-02)
- **AC-SET-14** `[manual]` Given the app is running, when I look up `database` from inside the `web-backend` container, then the name isn't found. `http://localhost:8080` gives no access to `auth-service`. (SET-07, 16)

**Core API**

- **AC-API-01** `[test]` Given a valid token, when `/api/me` is requested, then it returns the token's user ID and email. (API-01, 03)
- **AC-API-02** `[test]` Given a token that is expired, unsigned, signed with HS256 or with another key, or has a wrong issuer, wrong audience, missing `exp` or malformed `sub`, when it is used, then the response is `401`. (API-01)
- **AC-API-03** `[test]` Given known keys, when `auth-service` stops answering, then valid tokens still work. Given no known keys, the response is `503`. Many tokens naming unknown keys cause at most one fetch in 10 seconds. (API-02)
- **AC-API-04** `[test]` Given no token or session, when every route in both apps is requested, then all except the public lists return `401`. (API-04)
- **AC-API-05** `[test]` Given a real Supabase Auth container set up by `setup`, when a user signs up directly with it, then the core API accepts the token. (AUTH-02, 03, API-01)

**BFF**

BFF tests use the real Supabase Auth container. Failures it can't easily produce are simulated.

- **AC-BFF-01** `[test]` Given a new email, when I register, then I get `201`, a cookie with the BFF-06 attributes, and a body with only the user. Redis doesn't contain the plain session token. (BFF-02, 05, 06, 07)
- **AC-BFF-02** `[test]` Given `sam@example.com` exists, when I register ` Sam@Example.com `, then I get `409` with `email_taken`. I can sign in with either spelling. (BFF-01, 02, 03)
- **AC-BFF-03** `[test]` Given a password of 7 characters, 73 characters, or 40 characters that take 80 bytes, or a malformed email, when I register, then I get `422` naming the wrong field. Passwords of 8 characters and 72 bytes work. (BFF-01)
- **AC-BFF-04** `[test]` Given a registered user, when I sign in with a wrong password, then with an unknown email, then with a malformed one, then all three responses have the same status and body. (BFF-01, 03)
- **AC-BFF-05** `[test]` Given two simultaneous registrations with the same email, then one gets `201` and the other gets `409`. (BFF-02)
- **AC-BFF-06** `[test]` Given each kind of answer in the BFF-04 table, when I register or sign in, then the response is the one in the table. (BFF-04)
- **AC-BFF-07** `[test]` Given a session whose access token has expired, when five bootstrap requests arrive at once, then all return my user, and the session still works after the next renewal. (BFF-08, 12)
- **AC-BFF-08** `[test]` Given a session that `auth-service` has ended and whose access token has expired, when I request bootstrap, then `user` is null, the session is deleted and the cookie is cleared. (BFF-08, 12)
- **AC-BFF-09** `[test]` Given the core API or `auth-service` can't be reached, when I request bootstrap with a session that needs it, then I get `503` with `service_unavailable`, and the session still works afterwards. (BFF-08, GEN-13)
- **AC-BFF-10** `[test]` Given a valid session, when I sign in again with its cookie, then I get a new session token, and the old session and its refresh token stop working. (BFF-09)
- **AC-BFF-11** `[test]` Given the same user signed in on two devices, when one signs out, then its old cookie and refresh token stop working and the other device still works. A second sign-out returns `204`. With `auth-service` down, signing out still ends the session. (BFF-10)
- **AC-BFF-12** `[test]` Given `Origin: http://evil.example`, when a login is sent, then I get `403` with `origin_mismatch`. A matching `Origin`, or none, is accepted. (BFF-11)
- **AC-BFF-13** `[test]` Given the demo account is on and doesn't exist yet, when two demo requests arrive at once, then both sign in as `demo@example.com`. With it off, I get `404` with `demo_disabled`. (BFF-13)
- **AC-BFF-14** `[test]` Given the demo account is on or off, when I register its email or sign in with it and the right password, then I get `409` and `401`. (BFF-13)

**Pages**

- **AC-UI-01** `[e2e]` Given I'm signed out, when I open `/`, then I see the login page. One click on **Try the demo account** signs me in and shows the demo email. I stay signed in after a reload, and signing out returns me to the login page. (UI-01, 03, 05, SET-15)
- **AC-UI-02** `[manual]` Given I'm signed in, when I sign out and press Back, then I don't see signed-in content. (UI-05, 06)
- **AC-UI-03** `[manual]` Given `/login?next=https://evil.example` or `/login?next=//evil.example`, when I sign in, then I stay in the app. (UI-03)
- **AC-UI-04** `[manual]` Given a 360 px wide screen, when I use both forms with only a keyboard, then everything is readable and reachable. (GEN-10)
- **AC-UI-05** `[manual]` Given the register page, when I send a short password or a taken email, then I see a clear message, and the button is disabled while the request runs. (UI-02, 07)
- **AC-UI-06** `[manual]` Given I'm signed in, when I open `/login` or `/register`, then I go to `/`. The browser's network panel shows no `/api` requests. (UI-04, 08)

## Steps for the user

These are GitHub settings, so the coding agent doesn't do them. Do them once, after `ci-passed` has run for the first time on the pull request of task 1.04, and before merging it.

1. Open the repository on GitHub, then **Settings** > **Rulesets** > **New ruleset** > **New branch ruleset**.
2. Name it `Protect main`, set it to **Active**, and add the default branch as the target.
3. Keep the rules that restrict deletions and block force pushes.
4. Turn on the rule that requires a pull request before merging, with 0 required approvals. GitHub doesn't let you approve your own pull request.
5. Turn on the rule that requires status checks to pass, and add `ci-passed`.
6. Create the ruleset, then check that a pull request with a failing check can't be merged.

## Known limits

To be listed in the README:

- There is no limit on login attempts, email verification or password reset.
- Registration reveals whether an email already has an account. So does the time a failed login takes.
- Everyone using the demo account on one installation shares its data.
- After signing out, an access token copied from the server would still work in the core API for up to 10 minutes.
