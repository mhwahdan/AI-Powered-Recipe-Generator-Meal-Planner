# 0011: CI/CD with GitHub Actions, ending at published images

**Status:** Accepted; the publishing details are Proposed and will be settled in the step 5 spec

**Context.** The brief lists a CI/CD pipeline as a bonus and asks for a Docker Compose project. The repository is public on GitHub. No live demo is needed.

**Decision.**

- **CI, from step 1:** every pull request and every push to `main` runs the full set of checks. Fast checks run first, at the same time. The checks that need the whole app running start only if those pass.
- **One required check:** a last job named `ci-passed` succeeds only if every other job succeeded. A GitHub ruleset on `main` requires it. A job that is skipped because an earlier one failed can otherwise count as passing.
- **CD, from step 5:** after CI passes on `main`, publish the backend and frontend images to GitHub's container registry, tagged with the commit. A version tag such as `v1.0.0` also publishes images with that version and creates a GitHub release.
- **No deployment.** Delivery ends at images that anyone can run with Docker Compose.

**Why.** Reviewers can run the exact images that passed CI, without building them. A live site would add hosting, HTTPS and the risk of strangers using up the Gemini quota, and the brief doesn't ask for one.

**Consequences.** CI needs no Gemini key, because it uses sample data. New images on GitHub's registry are private at first, so each must be made public once by hand. The README will explain how a deploy step could be added.

**Sources**

- https://docs.github.com/en/pull-requests/how-tos/merge-and-close-pull-requests/troubleshooting-required-status-checks
- https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/creating-rulesets-for-a-repository
- https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry
