# Spec: Add Expense

## Overview

Step 7 replaces the `GET /expenses/add` stub with a working form that lets a
logged-in user record a new expense: amount, category, date and an optional
description. Until now the only expenses in Clarifund are the seeded demo rows,
so newly registered users see an empty profile with no way to fill it. This is
the first feature that writes user-entered data to the `expenses` table, and it
prepares the ground for editing (Step 8) and deleting (Step 9).

## Depends on

- Step 1: Database setup (`expenses` table and `CATEGORIES` in `database/db.py`)
- Step 3: Login and logout (`session["user_id"]`)
- Steps 4 and 5: Profile page wired to real data
- Step 6: Date filter (the new expense must respect the active filters)

## Routes

No new paths. The existing stub is replaced:

- `GET /expenses/add` — show the add-expense form — logged-in
- `POST /expenses/add` — validate and save the expense, then redirect to
  `/profile` — logged-in

## Database changes

No database changes. The `expenses` table already has `user_id`, `amount`,
`category`, `date` and `description`.

## Templates

- **Create:** `templates/add_expense.html`
  - Form that posts to `url_for('add_expense')` with these fields:
    - `amount` — `type="number"`, `step="0.01"`, `min="0.01"`, labelled with £,
      required
    - `category` — `<select>` built from `CATEGORIES`, with an empty
      "Choose a category" first option, required
    - `date` — `type="date"`, defaults to today, required
    - `description` — text, `maxlength="200"`, optional
  - "Add expense" submit button and a "Cancel" link to `url_for('profile')`
  - Shows the flashed error and keeps the entered values after a failed submit
- **Modify:** `templates/profile.html`
  - Add an "Add expense" link (`url_for('add_expense')`), visible both when
    expenses exist and in the "No expenses yet" state
  - Show `success` flash messages (only `error` messages are shown today)

## Files to change

- `app.py` — implement `add_expense()` for GET and POST
- `database/db.py` — add `create_expense(user_id, amount, category, expense_date, description)`
  that inserts one row and returns its id
- `templates/profile.html` — see Templates
- `static/css/profile.css` — style the "Add expense" link
- `CLAUDE.md` — mark `/expenses/add` as implemented in the route table

## Files to create

- `templates/add_expense.html`
- `static/css/expenses.css` — styles for the add-expense page

## New dependencies

No new dependencies.

## Rules for implementation

- No SQLAlchemy or ORMs
- Parameterised queries only
- Passwords hashed with werkzeug (no auth changes in this step)
- Use CSS variables — never hardcode hex values
- All templates extend `base.html`
- No inline styles or `<style>` tags
- The insert lives in `database/db.py`, not in the route and not in
  `database/queries.py`, which is read-only
- Logged-out users are redirected to login on both GET and POST. A session
  whose user no longer exists is cleared and redirected, as on `/profile`
- `user_id` comes only from the session, never from the form
- Validate on the server, whatever the browser already checks:
  - `amount` must be a finite number greater than 0 with at most 2 decimal
    places, and no more than 1,000,000. Reject `nan` and `inf`, which `float()`
    accepts
  - `category` must be one of `CATEGORIES`
  - `date` must be a valid `YYYY-MM-DD` date (reuse `_parse_date`). Past and
    future dates are both allowed
  - `description` is stripped, at most 200 characters, and stored as `NULL`
    when empty
- On a validation error, flash it with category `error` and re-render the form
  with the entered values. Nothing is saved
- On success, flash "Expense added." with category `success` and redirect with
  `url_for("profile")`, so refreshing the page does not add a duplicate
- Every POST form (register, login, add expense) sends a CSRF token; a missing
  or wrong token gets a 400

## Definition of done

- [ ] Visiting `/expenses/add` while logged out redirects to `/login`
- [ ] Visiting it while logged in shows the form, with today's date filled in
      and all 7 categories listed
- [ ] The profile page links to the form, including for a user with no expenses
- [ ] Submitting a valid expense redirects to `/profile` with "Expense added."
- [ ] The new expense appears in recent expenses (if among the 10 newest), and
      the total, count and category breakdown include it
- [ ] The amount is shown with the £ symbol
- [ ] Submitting with the description empty works and shows "—"
- [ ] A missing, zero, negative or non-numeric amount shows an error and saves
      nothing
- [ ] An unknown category or malformed date shows an error and saves nothing
- [ ] After an error, the entered values are still in the form
- [ ] Refreshing `/profile` after adding does not create a second copy
- [ ] The existing tests still pass (`pytest`)
