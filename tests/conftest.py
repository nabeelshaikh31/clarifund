import importlib

import pytest

import database.db as db


@pytest.fixture
def client(tmp_path, monkeypatch):
    # get_db() reads DB_PATH at call time, so patch it before app is imported
    # to keep tests off the real expense_tracker.db.
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "test.db"))
    import app as app_module

    app_module = importlib.reload(app_module)
    db.init_db()
    db.seed_db()
    app_module.app.config["TESTING"] = True
    # CSRF has its own tests in test_csrf.py.
    app_module.app.config["CSRF_ENABLED"] = False
    # Read uploads in this process, where tests can patch the reading code.
    app_module.app.config["ISOLATE_STATEMENT_READING"] = False
    return app_module.app.test_client()


def fetch_users():
    conn = db.get_db()
    try:
        return conn.execute("SELECT * FROM users ORDER BY id").fetchall()
    finally:
        conn.close()
