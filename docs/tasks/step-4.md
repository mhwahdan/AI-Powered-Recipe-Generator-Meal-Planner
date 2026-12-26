# Step 4 tasks: ratings and stats

These tasks split `docs/specs/04-ratings-and-stats.md`. The rules in "How to use this file" in `step-1.md` apply here too. In each task, change the listed operations from `draft` to `ready` in the contract files. That is the only change allowed there.

## Progress

- [ ] 4.01 Ratings and stats in the core API
- [ ] 4.02 Ratings and stats in the BFF and pages

---

## 4.01 Ratings and stats in the core API

**Builds:** RATE-01 to RATE-04, STAT-01
**Proves:** AC-RATE-01 to AC-RATE-04, AC-STAT-01, AC-STAT-02
**Operations:** `rateRecipe`, `deleteRating`, `getStats`

**Done when**
- The listed criteria pass, and the migration works both up and down.

## 4.02 Ratings and stats in the BFF and pages

**Builds:** RATE-05, STAT-02 to STAT-04
**Proves:** AC-STAT-03
**Operations:** `bffRateRecipe`, `bffDeleteRating`, `bffGetStats`

**Done when**
- The listed criterion passes in the running app. No operation is `draft` in either contract.
