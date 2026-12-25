# Spec: Delete Expense

## Overview

Step 9 replaces the `GET /expenses/<id>/delete` stub so a logged-in user can
remove an expense they recorded by mistake. Steps 7 and 8 let users add and
correct expenses, but a duplicate or wrong entry stays in their totals forever.
Deleting cannot be undone, so the user first sees a confirmation page showing
the expense, and only a CSRF-protected `POST` removes it. This completes the
add, edit and delete cycle for expenses.

## Depends on

- Step 1: Database setup (`expenses` table)
- Step 3: Login and logout (`session["user_id"]`)
- Steps 4 and 5: Profile page wired to real data
- Step 6: Date filter
- Step 7: Add expense (CSRF protection, `login_required`, `expenses.css`)
- Step 8: Edit expense (`get_expense`, the Actions column and the ownership check)

## Routes

No new paths. The existing stub is replaced:

- `GET /expenses/<int:id>/delete` — show the confirmation page; changes nothing
  — logged-in, owner only
- `POST /expenses/<int:id>/delete` — delete the expense, then redirect to
  `/profile` — logged-in, owner only

## Database changes

No database changes. No table references `expenses`, so a row can be removed
directly.

One helper is added to `database/db.py`:

- `delete_expense(expense_id, user_id)` — delete the row matching both ids and
  return the number of rows deleted (0 if it does not exist or belongs to
  another user)

## Templates

- **Create:** `templates/delete_expense.html`
  - Extends `base.html` and loads `css/expenses.css`
  - Heading "Delete expense" and a line saying this cannot be undone
  - Shows the expense's date, category, description ("—" when empty) and amount
    (with the `gbp` filter)
  - Form that posts to `url_for('delete_expense', id=expense['id'])`, with the
    CSRF token and a "Delete expense" submit button
  - A "Cancel" link to `url_for('profile')`
- **Modify:** `templates/profile.html`
  - Add a "Delete" link next to "Edit" in each row's Actions cell, built with
    `url_for('delete_expense', id=e['id'])`
  - Give each link an accessible name that identifies its row, as "Edit" does

## Files to change

- `app.py` — implement `delete_expense()` for GET and POST. The database helper
  has the same name, so import it under an alias or the route will shadow it:
  `from database.db import delete_expense as delete_expense_row`. Keep the route
  function named `delete_expense` so `url_for('delete_expense', ...)` works.
  Move the route out from under the "Placeholder routes" comment
- `database/db.py` — add `delete_expense()`
- `templates/profile.html` — see Templates
- `static/css/profile.css` — style the "Delete" link and space it from "Edit"
- `static/css/expenses.css` — style the confirmation details and the delete
  button, and update the "Add expense page only" header comment
- `tests/test_08-edit-expense.py` —
  `test_profile_has_no_delete_link_or_inline_edit_styles` asserts that the
  profile has no `/delete` link. Drop that assertion and rename the test
- `tests/test_csrf.py` — add `/expenses/1/delete` to the parametrised paths in
  `test_post_without_valid_token_is_rejected`
- `CLAUDE.md` — mark `/expenses/<id>/delete` as implemented in the route table

## Files to create

- `templates/delete_expense.html`

## New dependencies

No new dependencies.

## Rules for implementation

- No SQLAlchemy or ORMs
- Parameterised queries only
- Passwords hashed with werkzeug (no auth changes in this step)
- Use CSS variables — never hardcode hex values. The delete button and link use
  `--danger`
- All templates extend `base.html`
- No inline styles or `<style>` tags
- No JavaScript. The confirmation page replaces a `confirm()` dialog
- Use `url_for()` for every internal link
- The delete query lives in `database/db.py`, not in the route and not in
  `database/queries.py`, which is read-only
- A `GET` request never deletes anything
- The route uses `login_required`. Logged-out users are redirected to login on
  both GET and POST, before the expense is looked up
- `user_id` comes only from the session and the expense id only from the URL,
  never from the form
- The helper filters on `id = ? AND user_id = ?`
- A missing expense and another user's expense both return `abort(404)`, so the
  response does not reveal which ids exist
- An id too large for SQLite (for example `99999999999999999999`) must also give
  404, not a server error
- The `POST` requires a valid CSRF token; a missing or wrong token gets a 400
- On success, flash "Expense deleted." with category `success` and redirect with
  `url_for("profile")`
- Submitting the same delete twice gives 404 the second time and removes nothing
  else

## Definition of done

- [ ] Every row in recent expenses has a "Delete" link next to "Edit"
- [ ] The link opens a confirmation page showing that expense's date, category,
      description and amount in £
- [ ] Opening the confirmation page alone does not delete anything
- [ ] "Cancel" returns to `/profile` with the expense still there
- [ ] Confirming redirects to `/profile` with "Expense deleted."
- [ ] The row is gone, and the total, count, top category and category breakdown
      reflect the removal
- [ ] No other expense is changed
- [ ] Deleting the only expense shows the "No expenses yet" state
- [ ] Visiting a delete URL while logged out redirects to `/login`
- [ ] Visiting another user's expense id, or one that does not exist, gives 404,
      and nothing is deleted
- [ ] All tests pass (`pytest`)

## Out of scope

Undo, restoring deleted expenses, bulk delete, and a delete link on the edit
page. As with editing, only the 10 newest expenses in the selected date range
are listed, so an older one is reached by narrowing the date filter.
