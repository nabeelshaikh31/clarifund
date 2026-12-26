# Clarifund

Track every pound. Know where it goes. Clarifund is a lightweight personal expense tracker built with Flask and SQLite.

## Live demo

**https://clarifund.onrender.com**

> **Loading slowly?** The demo runs on Render's free plan. If nobody has visited for 15 minutes the app is asleep, so the first page can take about a minute to load. Please wait rather than refresh repeatedly.
>
> Register to try it. Data is reset from time to time, so don't enter real information.

> **Not on the live demo yet:** statement upload, repayments and the scrolling list of all expenses are newer than the deployed version, so you won't see them there until the next redeploy. To try them now, [run Clarifund locally](#run-locally). After that redeploy, PDF uploads will work but PNG and JPEG uploads will not, because the current Render setup does not install Tesseract.

## Screenshots

**Landing page**

![Landing page with the headline "Track every pound. Know where it goes."](docs/landing.png)


**Dashboard**

![Dashboard showing the Upload statement button, total spent, a category breakdown and recent expenses with repayments](docs/dashboard.png)

## Features

- Register, sign in and sign out
- Add, edit and delete expenses
- Upload a bank or card statement (PDF, PNG or JPEG), categorise each payee, and review before saving
- Record money paid back to you, so totals show what you actually spent
- Seven colour-coded categories
- Total spend, top category and a breakdown by category
- Scroll through every expense in the selected period
- Filter by this month, last 3 or 6 months, all time, or your own dates

## Tech stack

- **Backend:** Python, Flask, SQLite
- **Frontend:** Jinja2 templates, plain CSS and JavaScript
- **Testing:** pytest
- **Hosting:** gunicorn on Render

## Architecture

```
app.py          Routes, form validation, login and CSRF protection
database/
  db.py         Connection, schema, writes and record lookups
  queries.py    Read queries for the profile page
statements/     Reads and parses uploaded statements (no Flask or database code)
templates/      Jinja2 pages that share base.html
static/         CSS and JavaScript
tests/          pytest suite
.claude/        Claude Code specs, commands, agents, hooks and skills
```

## Run locally

You need Python 3.10 or newer. Reading screenshots also needs [Tesseract](https://tesseract-ocr.github.io/tessdoc/Installation.html), a free OCR program that runs on your own machine:

```bash
brew install tesseract                 # macOS
sudo apt-get install tesseract-ocr     # Debian or Ubuntu
```

```bash
git clone https://github.com/nabeelshaikh31/clarifund.git
cd clarifund
python3 -m venv venv
source venv/bin/activate          # Windows: venv\Scripts\activate
pip install -r requirements.txt
FLASK_DEBUG=1 python app.py       # Windows PowerShell: $env:FLASK_DEBUG=1; python app.py
```

Open http://localhost:5001. A local run creates a sample account, `demo@clarifund.com` with password `demo123`. The live demo does not have it.

## Uploading a statement

On the dashboard, choose **Upload statement**. The statement needs column headings for a date, the details, and money out or an amount, so keep the headings in a screenshot. Files can be up to 5 MB, PDFs up to 10 pages and screenshots up to 12 megapixels. A scanned PDF has no text to read, so upload a screenshot of it instead. The file is read on the server, in a separate process with time and memory limits, is not sent anywhere else and is not kept.

## Tests

```bash
pytest
```

## Built with Claude Code

I built Clarifund with [Claude Code](https://claude.com/claude-code), working feature by feature: **spec → build → test → review → ship**.

- [`CLAUDE.md`](CLAUDE.md): the project rules Claude follows
- [`.claude/specs/`](.claude/specs): a written spec for each feature
- [`.claude/commands/`](.claude/commands): custom commands such as `/create-spec`, `/test-feature`, `/code-review-feature` and `/ship-feature`
- [`.claude/agents/`](.claude/agents): subagents that write tests, run them, and review security and code quality
- [`.claude/settings.json`](.claude/settings.json): hooks that format Python with black and block some destructive commands
- [`.claude/skills/`](.claude/skills): a UI design skill
