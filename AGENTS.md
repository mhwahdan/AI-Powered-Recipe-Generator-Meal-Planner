# Rules for the coding agent

This repository is built from written specs. The specs are the source of truth for behaviour. Your job is to implement them, one small task at a time.

## Read before coding

1. `docs/specs/00-overview.md`: scope, architecture, data model and the rules that apply to every step
2. Your task in `docs/tasks/`, and the parts of the step's spec in `docs/specs/` that it names
3. `docs/api/openapi.yaml` and `docs/api/bff.openapi.yaml`: the contracts of the core API and the backend-for-frontend (BFF)
4. The notes in `docs/decisions/` that relate to your task: why the main technical choices were made

If two documents disagree, or a spec doesn't cover something that changes behaviour, stop and ask. Don't guess.

## Working rules

- **Approved specs only.** Each spec has a `Status` line. Implement a spec only when it says `Approved`. If it says `Draft`, stop and tell the user.
- **One task at a time.** Do only the task you were asked for, then stop, even if the next one looks easy. If an earlier task isn't ticked on `main`, stop and say so. Don't add endpoints, tables, pages or dependencies that only a later task or step needs.
- **Don't edit the specs to match the code.** Files under `docs/` and this file change only when the user asks. The one exception is ticking your finished task in `docs/tasks/`. If a spec looks wrong, say so and propose the change.
- **Respect the boundaries.** The React app calls only `/bff`. The BFF calls the core API and Supabase Auth over HTTP, and never touches PostgreSQL, Gemini or business rules. No code of ours reads the `auth` schema. See decisions 0008 and 0012.
- **Tests first.** Turn each acceptance criterion marked `[test]` or `[e2e]` into an automated test, run it to see it fail, then write the code. Put the criterion ID in the test name or docstring, for example `AC-BFF-04`.
- **Never weaken a check to make it pass.** Don't skip or delete tests, or loosen lint, type or contract rules.
- **No new tools or frameworks** beyond those named in the overview. Suggest one if you think it's needed.
- **Keep secrets out of Git.** Never skip the Gitleaks hook, for example with `--no-verify`. `.env` is ignored. `.env.example` lists every variable with a safe placeholder.
- **Check library documentation** before using an API you aren't sure of, especially the Gemini SDK, which changes often.

## Finding your way around the code

If `graphify-out/graph.json` exists, you can query the code map before a broad search, for example when tracing a bug or checking what a change affects:

- `graphify query "what uses the session token?"`
- `graphify path <A> <B>`
- `graphify explain <name>`

The map can be out of date. Run `graphify update .` after large changes, and always confirm an answer in the source. If Graphify isn't installed, carry on without it. The specs still decide what the code should do.

## Git

- **Each task gets its own branch and its own pull request.**
- Start from an up-to-date `main`: `git switch main`, then `git pull`. If the previous task's pull request isn't merged yet, stop and say so.
- Name the branch `task-<number>-<short-name>`, for example `task-1.02-backend-apps`. Never commit to `main`.
- Make small commits that each do one thing. Name the requirement in the message, for example `Add login endpoint (BFF-03)`.
- When the task is finished, push its branch and open a pull request into `main` with `gh pr create`. Use the task's number and name as the title. In the description, say what changed, which requirement and criterion IDs it covers, how you checked it, and what the user should try.
- If `gh` isn't installed or signed in, push the branch and give the user the link to open the pull request.
- Never merge, force-push or delete a branch on GitHub. The user reviews and merges.

## Before you say a task is finished

1. Run every check that exists so far, not only the new ones, and fix what fails.
2. Go through the task's "Done when" list. Tick the task only if all of it is true.
3. Commit the work, push the branch and open the pull request.
4. If CI exists, check its result and fix what fails on the same branch.
5. Report in a few lines, with the pull request's link: what you built, which requirement and criterion IDs it covers, what the user should look at or try, and anything unfinished or unchecked.

## Before you say a step is finished

1. Run the checks listed under "Checks before each merge" in the overview, and fix what fails.
2. Try each acceptance criterion marked `[manual]` in the running app. If you have Playwright's browser tools, use them for the page checks. If you can't check something, say which ones you did not check.
3. Report every requirement ID in the spec with the test or manual check that covers it. List anything incomplete plainly.
