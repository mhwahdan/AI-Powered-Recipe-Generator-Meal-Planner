# 0001: PostgreSQL as the database

**Status:** Accepted

**Context.** The brief allows PostgreSQL or MongoDB. Recipes, ingredients, meal plans, ratings and users refer to each other, and the stats page counts across them.

**Decision.** Use PostgreSQL 17, through SQLAlchemy and Alembic.

**Why.** Foreign keys enforce ownership and the rule that a recipe used in a plan can't be deleted. Grouped counts for stats are plain SQL. MongoDB would store Gemini's JSON more directly, but we validate and reshape that JSON anyway.

**Consequences.** Every schema change needs a migration.
