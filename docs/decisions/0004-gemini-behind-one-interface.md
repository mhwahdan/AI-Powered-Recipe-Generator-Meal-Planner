# 0004: Gemini behind one interface, with a sample mode

**Status:** Accepted. The API choice was settled by the step 2 spec

**Context.** Reviewers may not have a Gemini key, and tests must not depend on a paid, changing outside service.

**Decision.**

- One Python interface has two implementations: real Gemini and fixed sample data. An empty `GEMINI_API_KEY` selects the sample.
- The real one uses the official `google-genai` SDK. The default model is `gemini-3.5-flash-lite`, and `GEMINI_MODEL` changes it. This variable is added in step 2.
- Use the SDK's Interactions API with a JSON schema for the response, and `store=false`.
- Check every answer again with Pydantic before using it.

**Why.** Google recommends the Interactions API for new work, although the older `generateContent` is still supported. The Interactions API stores requests by default, which we don't need. Gemini ignores some schema rules, such as text length, so our own validation is required.

**Consequences.** The sample data must follow the same schema as real answers. The real path still needs a check by hand.

**Sources**

- https://ai.google.dev/gemini-api/docs/models/gemini-3.5-flash-lite
- https://ai.google.dev/gemini-api/docs/structured-output
- https://ai.google.dev/gemini-api/docs/migrate-to-interactions
