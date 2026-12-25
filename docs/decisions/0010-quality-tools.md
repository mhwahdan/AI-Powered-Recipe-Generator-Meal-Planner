# 0010: Playwright, Schemathesis and Gitleaks

**Status:** Accepted

**Context.** Most of the code is written by an AI agent from these specs. We need independent checks that the result works, follows the contracts and doesn't leak secrets.

**Decision.** Add three open-source tools in step 1. None of them is part of the running app.

| Tool | What it checks | Where it runs |
|---|---|---|
| Playwright | The main journeys in a real browser. One login test in step 1, then one or more for each step | CI, and by hand |
| Schemathesis | Many generated requests, including invalid ones, get answers that match the contracts | CI |
| Gitleaks | No secret is committed | Before each commit, and CI |

**Details worth knowing**

- **Schemathesis and our contract test do different jobs.** The contract test compares two documents. Schemathesis checks how the running API behaves. It can read our OpenAPI 3.1 files and select operations by `x-spec-status`.
- **Its `positive_data_acceptance` check is off.** Some of our rules are stricter than OpenAPI can express, such as what counts as a valid email, so refusing some generated input is correct.
- **Gitleaks needs one extra rule.** In our test, version 8.30.1 found a made-up key starting with `AQ.`, a format AI Studio now gives out, only when it was next to a name like `GEMINI_API_KEY`. With the rule in the step 1 spec, it found the key everywhere we put it.
- **Gitleaks gets only security fixes now.** That is enough for this project.

**Consequences.** CI takes longer, and there are more tools to keep up to date. The tool list is closed after this: a new tool needs its own decision note.

**Sources**

- https://github.com/microsoft/playwright
- https://github.com/schemathesis/schemathesis
- https://github.com/gitleaks/gitleaks
