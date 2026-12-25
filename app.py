import calendar
import os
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
    create_expense,
    create_user,
    delete_expense as delete_expense_row,
    get_db,
    get_expense,
    get_user_by_email,
    get_user_by_id,
    init_db,
    seed_db,
    update_expense,
)

app = Flask(__name__)
# Set SECRET_KEY when deploying. The random fallback is for local development:
# it signs everyone out whenever the server restarts.
app.secret_key = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["CSRF_ENABLED"] = True

MAX_AMOUNT = 1_000_000
MAX_DESCRIPTION_LENGTH = 200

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
            user_id, date_from=date_from, date_to=date_to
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

    return render_template("delete_expense.html", expense=expense)


@app.route("/terms")
def terms():
    return render_template("terms.html")


@app.route("/privacy")
def privacy():
    return render_template("privacy.html")


if __name__ == "__main__":
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1", port=5001)
