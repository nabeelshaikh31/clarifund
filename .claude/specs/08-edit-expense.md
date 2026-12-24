# Spec: Edit Expense

## Overview

Step 8 replaces the `GET /expenses/<id>/edit` stub with a working form that lets
a logged-in user correct an expense they recorded earlier: amount, category,
date and description. Since Step 7 users can add expenses, but a typo is
permanent. This step is the first to update existing rows, so it also
establishes the ownership check (a user can only reach their own expenses) that
deleting (Step 9) will need.

## Depends on

- Step 1: Database setup (`expenses` table and `CATEGORIES`)
- Step 3: Login and logout (`session["user_id"]`)
- Steps 4 and 5: Profile page wired to real data
- Step 6: Date filter
- Step 7: Add expense (`_validate_expense`, `add_expense.html`, CSRF protection,
  `login_required`)

## Routes

No new paths. The existing stub is replaced:

- `GET /expenses/<int:id>/edit` — show the form filled with the saved values —
  logged-in, owner only
- `POST /expenses/<int:id>/edit` — validate and update the expense, then
  redirect to `/profile` — logged-in, owner only

## Database changes

No database changes. All editable columns already exist on `expenses`.

Two helpers are added to `database/db.py`:

- `get_expense(expense_id, user_id)` — return the row, or `None` if it does not
  exist or belongs to another user
- `update_expense(expense_id, user_id, amount, category, expense_date, description)`
  — update `amount`, `category`, `date` and `description`, and return the number
  of rows changed

## Templates

- **Create:** `templates/edit_expense.html`
  - Extends `add_expense.html` (which extends `base.html`), so the form fields
    are written only once
  - Overrides the page title, heading ("Edit expense"), subtitle, form action
    (`url_for('edit_expense', id=expense_id)`) and submit label ("Save changes")
- **Modify:** `templates/add_expense.html`
  - Wrap the heading, subtitle, form action and submit label in Jinja blocks.
    The rendered add page must not change
- **Modify:** `templates/profile.html`
  - Add an "Actions" column to the recent expenses table with an "Edit" link per
    row, built with `url_for('edit_expense', id=e['id'])`
  - Give each link an accessible name that identifies its row, and give the cell
    a `data-label` for the narrow-screen layout
  - Change the empty-row `colspan` from 4 to 5

## Files to change

- `app.py` — implement `edit_expense()` for GET and POST
- `database/db.py` — add `get_expense()` and `update_expense()`
- `database/queries.py` — `get_recent_transactions()` also returns `id`
- `templates/add_expense.html` — see Templates
- `templates/profile.html` — see Templates
- `static/css/profile.css` — style the "Edit" link
- `tests/test_backend_connection.py` —
  `test_transactions_newest_first_with_expected_keys` compares the exact set of
  keys, so add `id` to it
- `CLAUDE.md` — mark `/expenses/<id>/edit` as implemented in the route table

## Files to create

- `templates/edit_expense.html`

## New dependencies

No new dependencies.

## Rules for implementation

- No SQLAlchemy or ORMs
- Parameterised queries only
- Passwords hashed with werkzeug (no auth changes in this step)
- Use CSS variables — never hardcode hex values
- All templates extend `base.html` (directly, or through `add_expense.html`)
- No inline styles or `<style>` tags in anything added by this step
- Use `url_for()` for every internal link
- The route uses `login_required`. Logged-out users are redirected to login on
  both GET and POST, before the expense is looked up
- `user_id` comes only from the session and the expense id only from the URL,
  never from the form
- Both helpers filter on `id = ? AND user_id = ?`
- A missing expense and another user's expense both return `abort(404)`, so the
  response does not reveal which ids exist
- An id too large for SQLite (for example `99999999999999999999`) must also give
  404, not a server error
- Reuse `_validate_expense`, so add and edit accept exactly the same input
- On GET, show the saved values, with the amount to 2 decimal places and an
  empty field for a `NULL` description
- On a validation error, flash it with category `error` and re-render the form
  with the submitted values. Nothing is saved
- On success, flash "Expense updated." with category `success` and redirect with
  `url_for("profile")`
- `created_at` and `user_id` are never changed
- The form sends the CSRF token; a missing or wrong token gets a 400
- Do not implement or link to delete (Step 9)

## Definition of done

- [ ] Every row in recent expenses has an "Edit" link that opens that expense
- [ ] The form is filled with the saved amount, category, date and description
- [ ] Saving a change redirects to `/profile` with "Expense updated."
- [ ] The row shows the new values, and the total, top category and category
      breakdown reflect them
- [ ] Saving does not create a second expense
- [ ] Clearing the description saves, and the row shows "—"
- [ ] Invalid amount, category or date shows an error, keeps the typed values and
      changes nothing
- [ ] "Cancel" returns to `/profile` without changing anything
- [ ] Visiting an edit URL while logged out redirects to `/login`
- [ ] Visiting another user's expense id, or one that does not exist, gives 404
- [ ] The add-expense page looks and works as before
- [ ] All tests pass (`pytest`)

## Out of scope

The profile page lists only the 10 newest expenses in the selected date range,
so an older expense is reached by narrowing the date filter. Pagination or a
full expense list is not part of this step.
