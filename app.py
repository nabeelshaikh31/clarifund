import calendar
import os
import re
import secrets
import sqlite3
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from functools import wraps

from flask import (
    Flask,
    abort,
    flash,
    g,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.security import check_password_hash

from database import queries
from database.db import (
    CATEGORIES,
    AlreadySavedError,
    RepaymentError,
    add_repayment,
    create_expense,
    create_user,
    delete_expense as delete_expense_row,
    delete_repayment,
    get_db,
    get_expense,
    get_user_by_email,
    get_user_by_id,
    init_db,
    save_statement,
    seed_db,
    update_expense,
)
from statements import (
    CHECK_STATUSES,
    StatementError,
    read_statement,
    read_statement_isolated,
    review,
)

app = Flask(__name__)
# Set SECRET_KEY when deploying. The random fallback is for local development:
# it signs everyone out whenever the server restarts.
app.secret_key = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["CSRF_ENABLED"] = True
MAX_UPLOAD_MB = 5
app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_MB * 1024 * 1024
# Read uploaded files in a separate process. Tests turn this off so they can
# patch the reading code.
app.config["ISOLATE_STATEMENT_READING"] = True

MAX_AMOUNT = 1_000_000
MAX_DESCRIPTION_LENGTH = 200
MAX_STATEMENT_ROWS = 150
# What an incoming amount repays: a row of this upload or a saved expense.
REPAYMENT_TARGET = re.compile(r"(new|saved):(\d{1,18})", re.ASCII)
UPLOAD_ID = re.compile(r"[0-9a-f]{32}")
MAX_ERRORS_SHOWN = 5
ALREADY_SAVED = (
    "That statement was already saved, or the page is out of date. Upload it again."
)

with app.app_context():
    init_db()
    seed_db()


@app.template_filter("gbp")
def format_gbp(value):
    return f"£{value:,.2f}"


@app.context_processor
def inject_current_user():
    user_id = session.get("user_id")
    return {"current_user": get_user_by_id(user_id) if user_id else None}


# ------------------------------------------------------------------ #
# CSRF protection and login guard                                     #
# ------------------------------------------------------------------ #


def csrf_token():
    """Return this session's CSRF token, creating it on first use."""
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_hex(32)
    return session["csrf_token"]


app.jinja_env.globals["csrf_token"] = csrf_token


@app.before_request
def check_csrf_token():
    if request.method != "POST" or not app.config["CSRF_ENABLED"]:
        return
    expected = session.get("csrf_token", "").encode()
    sent = request.form.get("csrf_token", "").encode()
    if not expected or not secrets.compare_digest(expected, sent):
        abort(400)


@app.after_request
def block_framing(response):
    """Stop other pages loading Clarifund in a frame (clickjacking)."""
    response.headers["X-Frame-Options"] = "DENY"
    return response


def login_required(view):
    """Redirect to login unless the session belongs to an existing user.

    The user is available to the view as g.user.
    """

    @wraps(view)
    def wrapped(*args, **kwargs):
        user_id = session.get("user_id")
        if not user_id:
            return redirect(url_for("login"))
        g.user = queries.get_user_by_id(user_id)
        if g.user is None:
            session.clear()
            return redirect(url_for("login"))
        return view(*args, **kwargs)

    return wrapped


# ------------------------------------------------------------------ #
# Date filter helpers                                                 #
# ------------------------------------------------------------------ #


def _parse_date(value):
    """Return value as YYYY-MM-DD text, or None if missing or malformed."""
    try:
        parsed = datetime.strptime(value or "", "%Y-%m-%d").date().isoformat()
    except ValueError:
        return None
    # strptime also accepts unpadded values such as 2025-1-5.
    return parsed if parsed == value else None


def _read_date_range(args):
    """Return (date_from, date_to), or (None, None) when no filter applies."""
    date_from = _parse_date(args.get("date_from"))
    date_to = _parse_date(args.get("date_to"))
    if not date_from or not date_to:
        return None, None
    if date_from > date_to:
        flash("Start date must be before end date.", "error")
        return None, None
    return date_from, date_to


def _months_ago(day, months):
    """Return the date this many calendar months before day."""
    year, month_index = divmod(day.year * 12 + day.month - 1 - months, 12)
    month = month_index + 1
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(day.day, last_day))


def _date_presets(today):
    """Return the quick-select ranges shown above the profile totals."""
    month_end = today.replace(day=calendar.monthrange(today.year, today.month)[1])
    ranges = [
        ("This Month", today.replace(day=1), month_end),
        ("Last 3 Months", _months_ago(today, 3) + timedelta(days=1), today),
        ("Last 6 Months", _months_ago(today, 6) + timedelta(days=1), today),
        ("All Time", None, None),
    ]
    return [
        {
            "label": label,
            "date_from": start.isoformat() if start else None,
            "date_to": end.isoformat() if end else None,
        }
        for label, start, end in ranges
    ]


# ------------------------------------------------------------------ #
# Expense form helpers                                                #
# ------------------------------------------------------------------ #


def _parse_amount(value):
    """Return value as a float, or None if it isn't a valid expense amount."""
    # Decimal also accepts digit separators such as 1_000.
    if "_" in value:
        return None
    try:
        amount = Decimal(value)
    except InvalidOperation:
        return None
    # is_finite() comes first: comparing a NaN Decimal raises.
    if not amount.is_finite() or not 0 < amount <= MAX_AMOUNT:
        return None
    if amount.as_tuple().exponent < -2:
        return None
    return float(amount)


def _validate_expense(form):
    """Return (values, None) for a valid form, or (None, error message)."""
    amount = _parse_amount(form.get("amount", ""))
    category = form.get("category", "")
    expense_date = _parse_date(form.get("date"))
    description = form.get("description", "").strip()

    if amount is None:
        return None, (
            f"Enter an amount between £0.01 and £{MAX_AMOUNT:,}, "
            "with up to 2 decimal places."
        )
    if category not in CATEGORIES:
        return None, "Choose a category."
    if expense_date is None:
        return None, "Enter a valid date."
    if len(description) > MAX_DESCRIPTION_LENGTH:
        return None, (
            f"Description must be {MAX_DESCRIPTION_LENGTH} characters or fewer."
        )

    return {
        "amount": amount,
        "category": category,
        "expense_date": expense_date,
        "description": description or None,
    }, None


def _render_expense_form(template, form, **extra):
    """Render an expense form with the choices and limits it needs."""
    return render_template(
        template,
        categories=CATEGORIES,
        form=form,
        max_amount=MAX_AMOUNT,
        max_description_length=MAX_DESCRIPTION_LENGTH,
        **extra,
    )


# ------------------------------------------------------------------ #
# Statement upload helpers                                            #
# ------------------------------------------------------------------ #


def _render_upload_form(status=200):
    page = render_template("upload_statement.html", max_mb=MAX_UPLOAD_MB)
    return page, status


def _review_meta(form):
    """Return the facts about an upload that travel with its review form."""
    status = form.get("check_status")
    return {
        "upload_id": form.get("upload_id", ""),
        "single_amount": form.get("single_amount") == "1",
        "check_status": status if status in CHECK_STATUSES else "unchecked",
        "check_date": _parse_date(form.get("check_date")) or "",
    }


def _render_review(rows, meta, start_at_summary=False):
    user_id = session["user_id"]
    view = review.build_view(
        rows,
        queries.get_expense_history(user_id),
        queries.get_repayment_history(user_id),
    )
    return render_template(
        "review_statement.html",
        categories=CATEGORIES,
        skip=review.SKIP,
        meta=meta,
        start_at_summary=start_at_summary,
        max_description_length=MAX_DESCRIPTION_LENGTH,
        **view,
    )


def _validate_repayment(amount, day, note):
    """Return (values, None) for a valid repayment, or (None, error message)."""
    amount, day, note = _parse_amount(amount), _parse_date(day), note.strip()
    if amount is None:
        return None, "Enter an amount above £0, with up to 2 decimal places."
    if day is None:
        return None, "Enter a valid date."
    if len(note) > MAX_DESCRIPTION_LENGTH:
        return None, f"Note must be {MAX_DESCRIPTION_LENGTH} characters or fewer."
    return {"amount": amount, "repaid_date": day, "description": note or None}, None


def _validate_statement(rows):
    """Return (expenses, repayments, errors) for the reviewed rows."""
    expenses, repayments, errors = [], [], []
    kept = {
        number
        for number, row in enumerate(rows)
        if row["kind"] == "out" and row["choice"] != review.SKIP
    }

    for number, row in enumerate(rows):
        name = f"{row['payee']} ({row['date']})"
        if number in kept:
            values, error = _validate_expense({**row, "category": row["choice"]})
            if error:
                errors.append(f"{name}: {error}")
            else:
                expenses.append({**values, "row": number})
        elif row["kind"] == "in" and row["choice"]:
            target = REPAYMENT_TARGET.fullmatch(row["choice"])
            values, error = _validate_repayment(
                row["amount"], row["date"], row["description"]
            )
            if target is None:
                errors.append(f"{name}: choose what this repays.")
            elif target[1] == "new" and int(target[2]) not in kept:
                errors.append(f"{name}: it repays a payment that isn't being saved.")
            elif error:
                errors.append(f"{name}: {error}")
            else:
                repayments.append({**values, "target": (target[1], int(target[2]))})

    return expenses, repayments, errors


def _plural(count, noun):
    return f"{count} {noun}{'' if count == 1 else 's'}"


def _saved_message(result):
    added = [
        _plural(result[key], noun)
        for key, noun in (("expenses", "expense"), ("repayments", "repayment"))
        if result[key]
    ]
    message = f"{' and '.join(added)} added."
    if result["capped"]:
        message += (
            f" {_plural(result['capped'], 'repayment')} recorded only up to "
            "what was outstanding."
        )
    return message


def _repaid_pence(repayments):
    return sum(round(r["amount"] * 100) for r in repayments)


# ------------------------------------------------------------------ #
# Routes                                                             #
# ------------------------------------------------------------------ #


@app.route("/")
def landing():
    return render_template("landing.html")


@app.route("/register", methods=["GET", "POST"])
def register():
    if session.get("user_id"):
        return redirect(url_for("profile"))

    if request.method == "GET":
        return render_template("register.html")

    if request.method != "POST":
        abort(405)

    name = request.form.get("name", "").strip()
    email = request.form.get("email", "").strip().lower()
    password = request.form.get("password", "")
    confirm_password = request.form.get("confirm_password", "")

    error = None
    if not name or not email or not password or not confirm_password:
        error = "All fields are required"
    elif password != confirm_password:
        error = "Passwords do not match"
    else:
        try:
            create_user(name, email, password)
        except sqlite3.IntegrityError:
            error = "Email already registered"

    if error:
        flash(error, "error")
        return render_template("register.html", name=name, email=email)

    flash("Account created. Please sign in.", "success")
    return redirect(url_for("login"))


@app.route("/login", methods=["GET", "POST"])
def login():
    if session.get("user_id"):
        return redirect(url_for("profile"))

    if request.method == "GET":
        return render_template("login.html")

    if request.method != "POST":
        abort(405)

    email = request.form.get("email", "").strip().lower()
    password = request.form.get("password", "")

    user = get_user_by_email(email) if email and password else None
    if user is None or not check_password_hash(user["password_hash"], password):
        flash("Invalid email or password.", "error")
        return render_template("login.html", email=email)

    session.clear()
    session["user_id"] = user["id"]
    return redirect(url_for("profile"))


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("landing"))


@app.route("/profile")
@login_required
def profile():
    user_id = session["user_id"]
    date_from, date_to = _read_date_range(request.args)

    return render_template(
        "profile.html",
        user=g.user,
        date_from=date_from,
        date_to=date_to,
        presets=_date_presets(date.today()),
        summary=queries.get_summary_stats(user_id, date_from, date_to),
        transactions=queries.get_recent_transactions(
            user_id, limit=None, date_from=date_from, date_to=date_to
        ),
        categories=queries.get_category_breakdown(user_id, date_from, date_to),
    )


@app.route("/analytics")
@login_required
def analytics():
    return render_template("analytics.html")


@app.route("/expenses/add", methods=["GET", "POST"])
@login_required
def add_expense():
    if request.method == "POST":
        values, error = _validate_expense(request.form)
        if error is None:
            create_expense(session["user_id"], **values)
            flash("Expense added.", "success")
            return redirect(url_for("profile"))
        flash(error, "error")
        form = request.form
    else:
        form = {"date": date.today().isoformat()}

    return _render_expense_form("add_expense.html", form)


@app.route("/expenses/<int:id>/edit", methods=["GET", "POST"])
@login_required
def edit_expense(id):
    user_id = session["user_id"]
    expense = get_expense(id, user_id)
    if expense is None:
        abort(404)

    if request.method == "POST":
        values, error = _validate_expense(request.form)
        if error is None:
            repaid = _repaid_pence(queries.get_repayments(id, user_id))
            if round(values["amount"] * 100) < repaid:
                error = (
                    f"{format_gbp(repaid / 100)} has been repaid on this expense, "
                    "so the amount can't be lower than that."
                )
        if error is None:
            if not update_expense(id, user_id, **values):
                abort(404)
            flash("Expense updated.", "success")
            return redirect(url_for("profile"))
        flash(error, "error")
        form = request.form
    else:
        form = {
            "amount": f"{expense['amount']:.2f}",
            "category": expense["category"],
            "date": expense["date"],
            "description": expense["description"] or "",
        }

    return _render_expense_form("edit_expense.html", form, expense_id=id)


@app.route("/expenses/<int:id>/delete", methods=["GET", "POST"])
@login_required
def delete_expense(id):
    user_id = session["user_id"]
    expense = get_expense(id, user_id)
    if expense is None:
        abort(404)

    if request.method == "POST":
        if not delete_expense_row(id, user_id):
            abort(404)
        flash("Expense deleted.", "success")
        return redirect(url_for("profile"))

    return render_template(
        "delete_expense.html",
        expense=expense,
        repayment_count=len(queries.get_repayments(id, user_id)),
    )


@app.route("/expenses/<int:id>/repayments", methods=["GET", "POST"])
@login_required
def expense_repayments(id):
    user_id = session["user_id"]
    expense = get_expense(id, user_id)
    if expense is None:
        abort(404)

    repayments = queries.get_repayments(id, user_id)
    repaid = _repaid_pence(repayments)
    outstanding = (round(expense["amount"] * 100) - repaid) / 100
    form = {"date": date.today().isoformat()}

    if request.method == "POST":
        form = request.form
        values, error = _validate_repayment(
            form.get("amount", ""), form.get("date"), form.get("description", "")
        )
        if error is None and not add_repayment(user_id, id, **values):
            error = f"Only {format_gbp(outstanding)} outstanding."

        if error is None:
            flash("Repayment added.", "success")
            return redirect(url_for("expense_repayments", id=id))
        flash(error, "error")

    return render_template(
        "repayments.html",
        expense=expense,
        repayments=repayments,
        repaid=repaid / 100,
        outstanding=outstanding,
        form=form,
        max_description_length=MAX_DESCRIPTION_LENGTH,
    )


@app.route("/expenses/<int:id>/repayments/<int:repayment_id>/delete", methods=["POST"])
@login_required
def remove_repayment(id, repayment_id):
    if not delete_repayment(repayment_id, id, session["user_id"]):
        abort(404)
    flash("Repayment removed.", "success")
    return redirect(url_for("expense_repayments", id=id))


@app.route("/expenses/upload", methods=["GET", "POST"])
@login_required
def upload_statement():
    if request.method == "POST":
        file = request.files.get("statement")
        if file is None or not file.filename:
            flash("Choose a file to upload.", "error")
            return _render_upload_form()
        read = (
            read_statement_isolated
            if app.config["ISOLATE_STATEMENT_READING"]
            else read_statement
        )
        try:
            statement = read(file.read(), date.today())
        except StatementError as error:
            flash(str(error), "error")
            return _render_upload_form()
        if len(statement.transactions) > MAX_STATEMENT_ROWS:
            flash(
                f"That statement has more than {MAX_STATEMENT_ROWS} transactions. "
                "Upload it in smaller parts.",
                "error",
            )
            return _render_upload_form()

        meta = {
            # Lets this review be saved once, so going Back cannot add it twice.
            "upload_id": secrets.token_hex(16),
            "single_amount": statement.single_amount,
            "check_status": statement.check.status,
            "check_date": (
                statement.check.date.isoformat() if statement.check.date else ""
            ),
        }
        rows = review.rows_from_statement(statement, MAX_DESCRIPTION_LENGTH)
        return _render_review(rows, meta)

    return _render_upload_form()


@app.route("/expenses/upload/save", methods=["POST"])
@login_required
def save_upload():
    form = request.form
    if not UPLOAD_ID.fullmatch(form.get("upload_id", "")):
        flash(ALREADY_SAVED, "error")
        return redirect(url_for("upload_statement"))

    rows = review.rows_from_form(form, MAX_STATEMENT_ROWS)
    if not rows or len(rows) > MAX_STATEMENT_ROWS:
        abort(400)
    meta = _review_meta(form)

    if form.get("action") == "swap" and meta["single_amount"]:
        meta.update(check_status="unchecked", check_date="")
        return _render_review(review.swap_direction(rows), meta)

    expenses, repayments, errors = _validate_statement(rows)
    if not errors and not expenses and not repayments:
        errors = ["Nothing is marked to be saved."]
    if not errors:
        try:
            result = save_statement(
                session["user_id"], expenses, repayments, meta["upload_id"]
            )
        except RepaymentError as error:
            errors = [str(error)]
        except AlreadySavedError:
            flash(ALREADY_SAVED, "error")
            return redirect(url_for("upload_statement"))
    if errors:
        for message in errors[:MAX_ERRORS_SHOWN]:
            flash(message, "error")
        if len(errors) > MAX_ERRORS_SHOWN:
            flash(f"And {len(errors) - MAX_ERRORS_SHOWN} more to fix.", "error")
        return _render_review(rows, meta, start_at_summary=True)

    flash(_saved_message(result), "success")
    return redirect(
        url_for("profile", date_from=min(result["dates"]), date_to=max(result["dates"]))
    )


@app.errorhandler(413)
def upload_too_large(error):
    if request.endpoint != "upload_statement":
        return error
    flash(f"That file is too big. The limit is {MAX_UPLOAD_MB} MB.", "error")
    return _render_upload_form(413)


@app.route("/terms")
def terms():
    return render_template("terms.html")


@app.route("/privacy")
def privacy():
    return render_template("privacy.html")


if __name__ == "__main__":
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1", port=5001)
