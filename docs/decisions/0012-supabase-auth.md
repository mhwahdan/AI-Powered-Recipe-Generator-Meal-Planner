# 0012: Supabase Auth for accounts and tokens

**Status:** Accepted

**Context.** The app needs accounts, passwords, access tokens and renewal. We compared writing this ourselves with Keycloak, Logto, FastAPI Users and Supabase Auth.

**Decision.** Run the open-source Supabase Auth server, `supabase/gotrue:v2.200.0`, as one container named `auth-service`. We use only the auth server, not the rest of Supabase or its cloud service.

- **Accounts:** it keeps them in its own schema, `auth`, in our PostgreSQL. Our code never reads that schema.
- **Who calls it:** the BFF, for sign-up, sign-in, renewal and sign-out. The browser can't reach it.
- **Tokens:** it signs access tokens with a private key that only it holds. The core API checks them with the public key.
- **Our part:** the login pages, the browser session (decision 0005) and turning its errors into ours.

**Why.** Password and token handling is security code we no longer write or maintain. It is lighter than Keycloak and lets us keep our own login pages. Because of the separate keys, no other service can create a token, even if it is broken into.

**What we found by running v2.200.0**

| Behaviour | What the design does |
|---|---|
| It won't start on a plain database | `setup` first creates a database role that owns the `auth` schema |
| Passwords use bcrypt and can't be longer than 72 bytes | The limit is 8 characters to 72 bytes |
| Email addresses with spaces around them are refused | The BFF trims them first |
| Two simultaneous sign-ups with one email give one `500` | The BFF retries once, which gives the correct "already exists" answer |
| A refresh token changes each time it's used. Parallel use within 10 seconds returns the same new one. Later reuse ends the session | The BFF always saves the new token |
| Sign-out needs a valid access token, and by default ends every session | The BFF renews first if needed, and uses `scope=local` |
| An unknown email is refused faster than a wrong password | Listed as a known limit. Registration reveals the same thing |

**Consequences.**

- There is one more container, and sign-in stops working if it is down. People who are already signed in can continue for up to 10 minutes.
- Its tables hold refresh tokens in readable form, so access to the database must stay restricted.
- Our tables store the user's ID without a foreign key to its tables. Deleting accounts is out of scope. If it's added later, it must also delete that user's data.

**Sources**

- https://github.com/supabase/auth
- https://github.com/supabase/auth/releases/tag/v2.200.0
