# Spec: Upload Bank Statement

## Overview

Step 10 lets a logged-in user upload a bank or card statement (HSBC, American
Express or another bank with similar columns) as a digital PDF or a screenshot, instead of typing each expense by hand. The server reads the file
with traditional tools (PDF text extraction and Tesseract OCR, no LLM), checks
the figures against the printed balances, then walks the user through the
payees one at a time to choose a category or mark them "Not an expense". Money
coming in can be linked to the expense it pays back (a friend's share, a
refund), so totals show what the user really spent. Nothing from a statement is
saved until the user has reviewed a final summary.

## Depends on

- Step 1: Database setup (`expenses` table and `CATEGORIES`)
- Step 3: Login and logout (`session["user_id"]`)
- Steps 4 and 5: Profile page wired to real data
- Step 6: Date filter
- Step 7: Add expense (`_validate_expense`, CSRF protection, `login_required`,
  `expenses.css`)
- Step 8: Edit expense (changed here to respect repayments)
- Step 9: Delete expense (changed here to remove repayments too)

## Routes

- `GET /expenses/upload` — show the upload form — logged-in
- `POST /expenses/upload` — read the file and render the categorise and review
  page; saves nothing — logged-in
- `POST /expenses/upload/save` — validate the reviewed rows, insert them, then
  redirect to `/profile` — logged-in
- `GET /expenses/<int:id>/repayments` — show an expense, its repayments and a
  form to add one — logged-in, owner only
- `POST /expenses/<int:id>/repayments` — add a repayment by hand (for example
  cash) — logged-in, owner only
- `POST /expenses/<int:id>/repayments/<int:repayment_id>/delete` — remove one
  repayment — logged-in, owner only

The extracted rows travel between the last two requests as form fields. They are
not stored in the database, on disk or in the session cookie.

## Database changes

Two new tables, created by `init_db()` with `CREATE TABLE IF NOT EXISTS`, so
existing databases need no migration. No change to `expenses`.

`uploads` records each statement review that has been saved (`user_id`,
`upload_id`, `created_at`; primary key `user_id, upload_id`), so that the same
review cannot be saved twice. `repayments` has an index on `expense_id`.

`repayments`

| Column | Definition |
|---|---|
| `id` | `INTEGER PRIMARY KEY AUTOINCREMENT` |
| `user_id` | `INTEGER NOT NULL REFERENCES users(id)` |
| `expense_id` | `INTEGER NOT NULL REFERENCES expenses(id) ON DELETE CASCADE` |
| `amount` | `REAL NOT NULL` |
| `date` | `TEXT NOT NULL` |
| `description` | `TEXT` |
| `created_at` | `TEXT DEFAULT (datetime('now'))` |

`database/db.py`:

- `save_statement(user_id, expenses, repayments)` — insert everything in one
  transaction (all or none). A repayment points at a saved expense or at one of
  the expenses being inserted
- `add_repayment(...)` and `delete_repayment(...)`, filtered by `user_id`
- `update_expense()` refuses an amount below what has already been repaid

`database/queries.py`:

- A read helper for the user's past expenses (date, amount, repaid, description,
  category), used to suggest categories, offer expenses to link and flag
  possible duplicates
- A read helper for one expense's repayments
- `get_summary_stats`, `get_category_breakdown` and `get_recent_transactions`
  use the net cost (see Repayments and refunds)

## Reading statements

Put this in a new `statements/` package with no Flask and no database imports.

**Input.** Both file types become the same list of words with positions, so
there is only one parser.

- PDF: `pdfplumber` word extraction
- PNG or JPEG: `pytesseract.image_to_data`, after converting to greyscale,
  enlarging small images and cleaning the dotted shading behind the headings

**Generic layout.** There is one parser, driven by the column headings, with no
bank detection and no per-bank code. Bank wording lives in one table of heading
synonyms, so supporting a new term means adding a word, not a parser.

| Column | Required | Example headings |
|---|---|---|
| Date | Yes | Date, Transaction date |
| Details | Yes | Details, Description, Transaction, Transaction details, Payment type and details |
| Money out | One of these two, or Amount | Paid out, Money out, Out, Debit, Withdrawals |
| Money in | No | Paid in, Money in, In, Credit, Deposits |
| Amount | Instead of money out and in | Amount |
| Balance | No | Balance, End of day account balance |

- Headings are matched ignoring case, spacing and currency symbols. Columns may
  be in any order. With two date columns, use the transaction date
- A heading may wrap over several lines. Other columns (type, process date,
  foreign spend) are never read as amounts
- `CR` may sit on the line below its amount and still applies to it
- Text in brackets at the end of the details (a reference or an exchange
  rate) is the reference, not part of the payee
- Amounts are the figure in the money column, never a foreign amount quoted in
  the details
- Columns are located from the headings. Each amount belongs to the money column
  whose right edge is nearest to its own
- Dates are read day first: `12 Mar 26`, `12 March 2026`, `12/03/2026`,
  `12 Mar` or `Mar 12`. A date without a year takes it from a statement date or
  period on the page, allowing for December to January; failing that, the
  latest year that does not put it in the future
- A date applies to every following transaction until the next date
- A transaction ends on the line with its amount and may run over several lines.
  A leading payment type code (such as `DD`, `BP`, `VIS` or `)))`) is optional;
  it helps separate transactions but is not part of the payee
- The first details line is the payee; later lines are the reference
- Opening and closing rows (brought forward, carried forward, previous balance,
  new balance) and totals are never imported
- In a single Amount column, `CR` or the sign separates money in from money out.
  Where negative amounts are the spending (bank exports), they are money out;
  where credits are marked `CR` or negative among mostly positive amounts (card
  statements), positive amounts are money out. The review page shows which way
  it was read and offers a button to swap it
- A balance marked `D` or `DR` is overdrawn
- Only money out becomes expenses. Money in (pay, transfers received, refunds,
  card payments received) is never an expense or income. It is counted for the
  check and offered for linking as a repayment
- Identical payments on one statement are separate payments and all are kept
- Headings repeat on each page of a longer statement

**Balance check.** For a bank account, opening balance minus money out plus money
in must equal the closing balance, and so must each balance printed part way
down. For a card, previous balance plus charges minus credits must equal the new
balance. A card statement without balances is checked against its printed
total of new spending. Use `Decimal`, not floats. The result is one of: matches, does not match
(say after which date it first differs) or could not check (no balances or total found).
It warns and never blocks saving.

## Categorising and review

- Payments are grouped by payee, ignoring case and extra spaces
- One step per payee shows the payee, each payment's date, amount and reference,
  a button for every category in `CATEGORIES`, "Not an expense" and "Back",
  with progress such as "Payee 2 of 4"
- A choice applies to all of that payee's payments. "Choose separately" splits
  the group so each payment can be chosen on its own
- Suggestion, highlighted for the user to confirm: the category last used for
  this payee, otherwise a keyword match (for example `TESCO` → Food, `TFL` →
  Transport), otherwise none. A step cannot be passed without a choice
- A payment with the same date and amount as an existing expense is marked
  "Possible duplicate". The user still decides
- The final summary lists every payment with editable date, description, amount
  and category (including "Not an expense"), then every incoming amount with its
  link. It shows the totals paid, repaid and net, the balance check result and a
  "Save" button
- The balance check describes the figures as read, and the page says so
- Card repayments (for example a payment to American Express) are marked
  "Card repayment? Counting it may double your spending"

The summary table is the real form. The server renders it with a category
`<select>` per payment and per incoming amount, and the step-by-step view is
JavaScript that fills in those selects. Without JavaScript the table still
works, with incoming amounts defaulting to "Not spending-related".

The saved description is the payee, followed by `-` and the reference when
there is one, cut to `MAX_DESCRIPTION_LENGTH`.

## Repayments and refunds

A repayment is not income. It reduces the expense it pays back.

**Accounting rules**

- Net cost = amount paid − repayments. Totals, the category breakdown and the top
  category all use net cost
- The reduction belongs to the expense's category and date, even if the money
  arrived in a later month
- Repayments on one expense never exceed its amount. Compare in whole pence, and
  check and insert in one transaction
- If an incoming amount from a statement is more than what is still
  outstanding, only the outstanding part is recorded, and the page says so.
  Linking to an already fully repaid expense is refused
- A repayment typed by hand that is more than what is outstanding is refused
  with "Only £X outstanding"
- A fully repaid expense still counts as an expense, at £0.00. A category with a
  net total of zero is left out of the breakdown
- Without a repayment, an expense stays at its full amount

**During an upload**

- After the payee steps, each incoming amount gets a step with two choices:
  "Not spending-related" (pay, own transfers, card payments received) or
  "Repayment or refund of…" followed by an expense
- "Mark the rest as not spending-related" finishes this stage in one go
- The expenses offered are those from this upload being saved, plus saved
  expenses with an amount outstanding, dated from 90 days before to 30 days
  after the incoming amount. This works across accounts
- Suggestions are highlighted, never preselected in the step view: a matching
  merchant name, the same amount, or an even share (a half, third or quarter, to
  the nearest penny)
- A refund for a purchase that is not recorded is "Not spending-related", and the
  page explains this
- One incoming amount links to one expense
- An incoming amount with the same date and amount as a saved repayment is marked
  "Possible duplicate"

**By hand** — each recent expense has a "Repayment" link to add or remove
repayments, with amount, date and an optional note.

**Display** — an expense with repayments shows its net cost, with the paid and
repaid amounts beneath, for example "Paid £60.00, repaid £30.00".

## Templates

- **Create:** `templates/upload_statement.html`
  - Extends `base.html` and loads `css/expenses.css`
  - `multipart/form-data` form with a CSRF token, one file field accepting
    `.pdf`, `.png`, `.jpg` and `.jpeg`, and a "Read statement" button
  - States the columns a statement needs and the size limit, that the file is not kept, and a
    "Cancel" link to `url_for('profile')`
- **Create:** `templates/review_statement.html`
  - Extends `base.html`, loads `css/upload.css` and, in the `scripts` block,
    `js/upload.js`
  - The payee steps and summary described above
- **Create:** `templates/repayments.html` — the expense's paid, repaid and net
  figures, its repayments with a "Remove" button each, and the add form
- **Modify:** `templates/profile.html` — add an "Upload statement" link next to
  "Add expense", visible in the empty state too; add the "Repayment" link and
  the paid and repaid line to recent expenses
- **Modify:** `templates/delete_expense.html` — say that the expense's
  repayments are removed with it
- **Modify:** `templates/privacy.html` — say that uploaded statements are read on
  our server, sent to no third party and not kept, and update the date

## Files to change

- `app.py` — the new routes, upload size limit, a friendly 413 response and the
  edit route's repaid limit
- `database/db.py`, `database/queries.py` — see Database changes
- `templates/profile.html`, `templates/delete_expense.html`,
  `templates/privacy.html` — see Templates
- `static/css/profile.css` — style the new links and the repaid line
- `static/css/expenses.css` — style the file field and repayments page, update
  its header comment
- `tests/test_backend_connection.py` — recent transactions gain a `repaid` key
- `requirements.txt` — add the three packages, pinned
- `README.md` — how to install Tesseract locally and what upload supports
- `CLAUDE.md` — add the routes and `statements/` package, and record the new
  dependencies

## Files to create

- `statements/__init__.py`
- `statements/reader.py` — file to positioned words
- `statements/parser.py` — words to transactions and balance check
- `statements/categories.py` — payee grouping and category suggestions
- `statements/repayments.py` — repayment suggestions
- `statements/review.py` — the rows shown on the review page
- `statements/isolation.py`, `statements/worker.py` — read a file in a separate
  process with time and memory limits
- `templates/upload_statement.html`
- `templates/review_statement.html`
- `templates/repayments.html`
- `static/css/upload.css`
- `static/js/upload.js`
- `tests/test_10-upload-bank-statement.py`

## New dependencies

Approved for this step:

- pip: `pdfplumber`, `pytesseract`, `Pillow`
- System: Tesseract (`brew install tesseract` locally)

## Rules for implementation

- No SQLAlchemy or ORMs
- Parameterised queries only
- Passwords hashed with werkzeug (no auth changes in this step)
- Use CSS variables — never hardcode hex values
- All templates extend `base.html`
- No inline styles or `<style>` tags
- Vanilla JS only
- Use `url_for()` for every internal link
- No LLM and no external API. The file never leaves the server
- All new routes use `login_required`, and every POST requires a CSRF token
- Another user's expense or repayment, or a missing one, gives 404
- A linked expense id from the form must belong to the user. A link to a row
  marked "Not an expense", or to an already fully repaid expense, saves
  nothing and shows the review page again
- Queries that join or sub-select `repayments` must qualify column names:
  both tables have `date`, `amount` and `user_id`
- `user_id` comes only from the session
- Check the file type by its first bytes, not only its name
- Limits: 5 MB, 10 PDF pages, 20,000 characters a page, 20,000 words, a
  12 megapixel image, 12 seconds for each OCR reading and 150 transactions per
  upload. The save form is urlencoded, not multipart
- A file is read in a separate process that is stopped after 25 seconds or at
  400 MB of memory
- A file that is missing, the wrong type, too large, corrupt,
  password-protected, unreadable or missing the required columns flashes a clear
  message. Never a 500
- Do not keep uploaded files and do not log statement contents
- Treat the submitted rows as untrusted: validate every row to be saved with
  `_validate_expense`. If any row is invalid, save nothing and show the review
  page again with the user's values
- After saving, flash how many expenses and repayments were added and redirect
  to `/profile` filtered to the dates of the affected expenses, so older
  statements are visible
- **Never commit a real statement.** Tests and examples use made-up names,
  references and amounts
- No bank names in parsing logic
- Build and test in two parts: first upload and spending, then repayments
- Parser tests work from made-up word lists and a small made-up PDF, so they run
  without Tesseract. Tests that need Tesseract are skipped when it is missing

## Definition of done

- [ ] The profile page links to the upload form; logged out, all the new routes
      redirect to `/login`
- [ ] Digital PDFs in a made-up HSBC-style layout, an Amex-style layout and a
      third layout with different headings produce the right dates, payees,
      references and money out amounts
- [ ] A clear screenshot of the same layouts produces the same result
- [ ] Money in and balance rows are not offered as expenses
- [ ] The balance check reports a match on a correct statement, a mismatch when
      a figure is wrong, and "could not check" without both balances
- [ ] Each payee is shown once with all 7 categories and "Not an expense"
- [ ] "Back" returns to the previous payee with the choice still selected
- [ ] "Choose separately" allows different categories for one payee's payments
- [ ] A payee categorised in an earlier import is suggested next time
- [ ] Uploading the same statement again marks the rows as possible duplicates
- [ ] Nothing is saved before "Save"
- [ ] Edits made on the summary are what gets saved
- [ ] "Not an expense" rows are not saved
- [ ] Saved expenses appear in recent expenses and the totals and categories
- [ ] Linking £30 to a £60 Food expense makes the total and Food show £30
- [ ] The reduction stays in the expense's month, whatever the repayment's date
- [ ] An incoming amount can be linked to an expense from the same upload or a
      saved one
- [ ] "Not spending-related" amounts change no total
- [ ] Repayments cannot exceed the expense, including by editing the expense
      amount down
- [ ] A repayment can be added and removed by hand, and totals follow
- [ ] Deleting an expense also deletes its repayments
- [ ] No user can see or change another user's repayments
- [ ] A wrong, oversized or unreadable file shows a message and saves nothing
- [ ] All tests pass (`pytest`)

## Out of scope

Statements without column headings, foreign currency conversion, CSV import, scanned (image-only) PDFs, HEIC photos, a "Transfers"
category, remembering "Not an expense" choices, deleting data on logout, an
"owed to me" tracker, splitting one incoming amount across several expenses
(add the others by hand) and recording income.

## Risks to check early

- OCR may misread the italic headings on the shaded band. Try a real-layout
  screenshot locally before building the review page
- "Any layout" cannot be guaranteed. The rules come from one screenshot each of
  HSBC, Amex and Starling; no real PDF has been examined yet
- OCR may miss small or short headings such as Amex's two-line date headings
  and Starling's "IN" and "OUT"

## Deployment (later step)

This step is built and tested locally. Do not merge to `main` before deployment
is done: merging redeploys the live demo, which has no Tesseract. Deployment
needs a Docker runtime on Render, then a check of OCR speed and memory on the
free plan.
