# 0006: The API contract is written first

**Status:** Accepted

**Context.** We follow a spec-driven approach. FastAPI normally generates its OpenAPI document from the code, which would make the code lead.

**Decision.** Two contracts are written and reviewed before the code: `docs/api/openapi.yaml` for the core API and `docs/api/bff.openapi.yaml` for the BFF. A test compares each with the document FastAPI generates. The frontend's types are generated from the BFF contract.

**Why.** The API can be reviewed before it exists, and no part can drift from it unnoticed.

**Consequences.** Each API change touches a contract and the code. The comparison ignores wording and order, so that harmless differences don't fail the build.
