# 0013: Vitest and React Testing Library

**Status:** Accepted

**Context.** The React app was tested only through Playwright, which needs all the containers running. Rules such as which address a user may return to after sign-in have many cases, and those are slow and awkward to check in a real browser.

**Decision.** Add Vitest with React Testing Library for unit tests of the React app. They are development packages only, so nothing is added to the running app.

- Tests are in `frontend/tests` and run with `npm test`, without containers or a browser. jsdom stands in for the browser page.
- They run in the CI job `frontend`.
- They cover functions, hooks and single components. Playwright still covers the main journeys, and anything that depends on a real browser, such as layout and dialogs.

**Why.** Vitest is made for Vite projects, which this app already is. React Testing Library finds elements by their role and label, as a user does, so tests don't depend on how a component is built.

**Consequences.** There are a few more packages to keep up to date. This extends the tool list of decision 0010, which is closed again after this.

**Sources**

- https://github.com/vitest-dev/vitest
- https://github.com/testing-library/react-testing-library
