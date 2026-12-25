# 0005: A session cookie for the browser, short-lived tokens for the API

**Status:** Accepted

**Context.** Each user has their own data, so the app needs login. Supabase Auth manages accounts and tokens (decision 0012). The browser talks to the BFF, and the BFF talks to the core API (decision 0008).

**Decision.**

- The browser gets only a random session token in an `HttpOnly`, `SameSite=Lax` cookie.
- The BFF keeps the session in Redis, under a hash of that token. The session holds the access and refresh tokens from Supabase Auth.
- Access tokens last 10 minutes, and the BFF renews them when needed. A sign-in lasts 7 days.

**Why.** Page scripts can't read any token. Signing out ends the browser's session at once. Any BFF copy can serve any user.

**Consequences.** Redis is needed from step 1 and keeps its data in a volume, so a restart doesn't sign everyone out. The core API accepts an access token until it expires, even after sign-out, but only the BFF had a copy. Browsers send cookies automatically, so the BFF also checks the `Origin` header.
