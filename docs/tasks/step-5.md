# Step 5 tasks: polish and delivery

These tasks split `docs/specs/05-polish.md`. The rules in "How to use this file" in `step-1.md` apply here too.

## Progress

- [x] 5.01 Fewer Gemini calls
- [ ] 5.02 Published images
- [ ] 5.03 Final polish and README

---

## 5.01 Fewer Gemini calls

**Builds:** SAVE-01 to SAVE-07
**Proves:** AC-SAVE-01 to AC-SAVE-04

- Make the contract changes the spec lists, and no others.
- Tests control the date instead of waiting.

**Done when**
- The listed criteria pass, and `.env.example` has the new settings.

## 5.02 Published images

**Builds:** PUB-01 to PUB-05
**Proves:** AC-PUB-01, once it is merged

- Add the jobs to `ci.yml`, and `compose.images.yaml`.
- Don't create a tag or a release. The user approves that.

**Done when**
- The workflow is valid, and both images build for both platforms.
- The user has been told how to make the packages public.

## 5.03 Final polish and README

**Builds:** FIN-01 to FIN-04
**Proves:** AC-FIN-01, AC-PUB-02

- Do this last, after step 6 if that is built.

**Done when**
- The listed criteria pass. Every requirement of every step has a test or check, or is listed as a known limit.
