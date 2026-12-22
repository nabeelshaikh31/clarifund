---
name: test-db-isolation
description: How Clarifund tests stay off the real expense_tracker.db, and which file covers the profile date filter
metadata:
  type: project
---

Never import `app` at the top of a test module. Use the `client` fixture in `tests/conftest.py`.

**Why:** importing `app.py` runs `init_db()` and `seed_db()`, so an import before the fixture patches `database.db.DB_PATH` would hit the real database.

**How to apply:** `database.db` and `database.queries` are safe to import at module level. The demo seed is dated within the current month, so for date logic create a fresh user and insert dates relative to today.

The profile date filter (spec 06) is covered by `tests/test_06-date-filter-profile-page.py`.
