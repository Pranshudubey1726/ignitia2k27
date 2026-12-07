"""Ignitia Tickets: event registration with a dummy payment gateway."""
import hmac
import io
import os
import re
import secrets
import sqlite3
from functools import wraps

import segno
from flask import (Flask, abort, flash, g, redirect, render_template, request,
                   session, url_for)
from werkzeug.middleware.proxy_fix import ProxyFix

# Sample data. Replace with the real Ignitia line-up. Prices are in rupees.
SAMPLE_EVENTS = [
    ("hackathon", "Code Sprint Hackathon", "Build and demo a working product in one day.", "Day 1, 10:00 AM", "Lab Block", 199, 60),
    ("web-workshop", "Web Dev Workshop", "Go from a blank file to a deployed site.", "Day 1, 2:00 PM", "Seminar Hall", 99, 80),
    ("ui-ux", "UI/UX Design Jam", "Redesign a campus problem in teams.", "Day 2, 11:00 AM", "Design Studio", 149, 40),
    ("debugging", "Bug Hunt", "Find and fix planted bugs against the clock.", "Day 2, 3:00 PM", "Lab Block", 49, 50),
]

# The gateway accepts only these test values, so real card data is never usable.
TEST_CARDS = {"4111111111111111": True, "4000000000000002": False}
TEST_UPI = {"success@demopay": True, "fail@demopay": False}


def create_app(config=None):
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=os.environ.get("SECRET_KEY") or secrets.token_hex(32),
        DATABASE=os.environ.get("DATABASE", os.path.join(app.root_path, "data", "tickets.db")),
        ADMIN_PASSWORD=os.environ.get("ADMIN_PASSWORD", ""),
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE") == "1",
        MAX_CONTENT_LENGTH=64 * 1024,
    )
    app.config.update(config or {})
    app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1, x_host=1)
    init_db(app.config["DATABASE"])

    def db():
        if "db" not in g:
            g.db = connect(app.config["DATABASE"])
        return g.db

    @app.teardown_appcontext
    def close_db(_error):
        conn = g.pop("db", None)
        if conn:
            conn.close()

    @app.before_request
    def check_csrf():
        if request.method == "POST":
            sent = request.form.get("csrf_token", "")
            if not sent or not hmac.compare_digest(sent.encode(), session.get("csrf", "").encode()):
                abort(400, "Your session expired. Go back, reload the page and try again.")

    @app.context_processor
    def inject_csrf():
        def csrf_token():
            if "csrf" not in session:
                session["csrf"] = secrets.token_urlsafe(24)
            return session["csrf"]
        return {"csrf_token": csrf_token}

    def events_with_seats(slug=None):
        sql = """SELECT e.*, e.capacity - COUNT(o.id) AS seats_left FROM events e
                 LEFT JOIN orders o ON o.event_slug = e.slug AND o.status = 'PAID'"""
        if slug:
            return db().execute(sql + " WHERE e.slug = ? GROUP BY e.slug", (slug,)).fetchone()
        return db().execute(sql + " GROUP BY e.slug ORDER BY e.starts, e.title").fetchall()

    def get_order(token):
        order = db().execute(
            """SELECT o.*, e.title, e.starts, e.venue FROM orders o
               JOIN events e ON e.slug = o.event_slug WHERE o.token = ?""", (token,)).fetchone()
        if not order:
            abort(404)
        return order

    @app.get("/")
    def home():
        return render_template("home.html", events=events_with_seats())

    @app.route("/events/<slug>", methods=["GET", "POST"])
    def register(slug):
        event = events_with_seats(slug) or abort(404)
        errors, form = {}, {}
        if request.method == "POST":
            form = {k: request.form.get(k, "").strip() for k in ("name", "email", "phone")}
            form["email"] = form["email"].lower()
            if not 2 <= len(form["name"]) <= 60:
                errors["name"] = "Enter your name (2 to 60 characters)."
            if len(form["email"]) > 120 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", form["email"]):
                errors["email"] = "Enter a valid email address."
            if not re.fullmatch(r"[6-9]\d{9}", form["phone"]):
                errors["phone"] = "Enter a 10-digit mobile number."
            if event["seats_left"] <= 0:
                errors["form"] = "This event is sold out."
            elif db().execute("SELECT 1 FROM orders WHERE event_slug=? AND email=? AND status='PAID'",
                              (slug, form["email"])).fetchone():
                errors["form"] = "This email already has a ticket for this event."
            if not errors:
                token = secrets.token_urlsafe(18)
                with db():
                    # The price comes from the database, never from the browser.
                    db().execute(
                        "INSERT INTO orders (token, event_slug, name, email, phone, amount) VALUES (?,?,?,?,?,?)",
                        (token, slug, form["name"], form["email"], form["phone"], event["price"]))
                return redirect(url_for("pay", token=token))
        return render_template("register.html", event=event, errors=errors, form=form)

    @app.route("/pay/<token>", methods=["GET", "POST"])
    def pay(token):
        order = get_order(token)
        if order["status"] == "PAID":
            return redirect(url_for("ticket", token=token))
        if order["status"] == "CANCELLED":
            return render_template("cancelled.html", order=order)
        error = None
        if request.method == "POST":
            method = request.form.get("method")
            if method == "card":
                approved = TEST_CARDS.get(re.sub(r"\s", "", request.form.get("card", "")))
            elif method == "upi":
                approved = TEST_UPI.get(request.form.get("upi", "").strip().lower())
            else:
                approved = None
            if approved is None:
                error = "Use one of the test values shown. Never enter real payment details."
            else:
                error = settle(db(), token, method.upper(), approved)
                if not error:
                    return redirect(url_for("ticket", token=token))
        return render_template("pay.html", order=get_order(token), error=error)

    @app.post("/pay/<token>/cancel")
    def cancel(token):
        get_order(token)
        with db():
            db().execute("UPDATE orders SET status='CANCELLED' WHERE token=? AND status!='PAID'", (token,))
        return redirect(url_for("pay", token=token))

    @app.get("/ticket/<token>")
    def ticket(token):
        order = get_order(token)
        if order["status"] != "PAID":
            return redirect(url_for("pay", token=token))
        buffer = io.BytesIO()
        segno.make(order["ticket_code"], error="m").save(buffer, kind="svg", scale=6, border=2, light="#fff")
        qr = buffer.getvalue().decode().split("?>", 1)[-1]
        return render_template("ticket.html", order=order, qr=qr)

    @app.route("/find", methods=["GET", "POST"])
    def find():
        error = None
        if request.method == "POST":
            row = db().execute(
                "SELECT token FROM orders WHERE ticket_code=? AND email=? AND status='PAID'",
                (request.form.get("code", "").strip().upper(),
                 request.form.get("email", "").strip().lower())).fetchone()
            if row:
                return redirect(url_for("ticket", token=row["token"]))
            error = "No ticket matches that code and email."
        return render_template("find.html", error=error)

    def admin_required(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not session.get("admin"):
                return redirect(url_for("admin_login"))
            return view(*args, **kwargs)
        return wrapped

    @app.route("/admin/login", methods=["GET", "POST"])
    def admin_login():
        password = app.config["ADMIN_PASSWORD"]
        error = None
        if request.method == "POST":
            if password and hmac.compare_digest(request.form.get("password", "").encode(), password.encode()):
                session.clear()
                session["admin"] = True
                return redirect(url_for("admin"))
            error = "Wrong password."
        return render_template("login.html", error=error, enabled=bool(password))

    @app.get("/admin")
    @admin_required
    def admin():
        orders = db().execute(
            """SELECT o.*, e.title FROM orders o JOIN events e ON e.slug=o.event_slug
               ORDER BY o.id DESC LIMIT 200""").fetchall()
        stats = db().execute(
            """SELECT COUNT(*) AS sold, COALESCE(SUM(amount),0) AS revenue,
                      COALESCE(SUM(checked_in),0) AS checked_in FROM orders WHERE status='PAID'""").fetchone()
        return render_template("admin.html", orders=orders, stats=stats)

    @app.post("/admin/checkin")
    @admin_required
    def checkin():
        code = request.form.get("code", "").strip().upper()
        with db():
            changed = db().execute(
                "UPDATE orders SET checked_in=1 WHERE ticket_code=? AND status='PAID' AND checked_in=0",
                (code,)).rowcount
        flash(f"{code} checked in." if changed else "Ticket not found or already used.")
        return redirect(url_for("admin"))

    @app.post("/admin/logout")
    def logout():
        session.clear()
        return redirect(url_for("home"))

    @app.get("/health")
    def health():
        db().execute("SELECT 1")
        return {"status": "ok"}

    return app


def connect(path):
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(path):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    conn = connect(path)
    with conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS events (
                slug TEXT PRIMARY KEY, title TEXT NOT NULL, summary TEXT NOT NULL,
                starts TEXT NOT NULL, venue TEXT NOT NULL,
                price INTEGER NOT NULL, capacity INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY, token TEXT UNIQUE NOT NULL,
                event_slug TEXT NOT NULL REFERENCES events(slug),
                name TEXT NOT NULL, email TEXT NOT NULL, phone TEXT NOT NULL,
                amount INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'PENDING',
                method TEXT, ticket_code TEXT UNIQUE, checked_in INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        """)
        conn.executemany("INSERT OR IGNORE INTO events VALUES (?,?,?,?,?,?,?)", SAMPLE_EVENTS)
    conn.close()


def settle(conn, token, method, approved):
    """Apply the gateway result in one locked transaction. Returns an error or None."""
    with conn:
        conn.execute("BEGIN IMMEDIATE")  # stops two buyers taking the last seat
        order = conn.execute("SELECT * FROM orders WHERE token=?", (token,)).fetchone()
        if order["status"] == "PAID":
            return None  # a repeated submit must not charge twice
        if order["status"] == "CANCELLED":
            return "This order was cancelled."
        if not approved:
            conn.execute("UPDATE orders SET status='FAILED', method=? WHERE id=?", (method, order["id"]))
            return "Payment declined by the demo bank. You can try again."
        paid = conn.execute("SELECT COUNT(*) FROM orders WHERE event_slug=? AND status='PAID'",
                            (order["event_slug"],)).fetchone()[0]
        capacity = conn.execute("SELECT capacity FROM events WHERE slug=?",
                                (order["event_slug"],)).fetchone()[0]
        if paid >= capacity:
            return "Sorry, the event sold out before your payment. Nothing was charged."
        if conn.execute("SELECT 1 FROM orders WHERE event_slug=? AND email=? AND status='PAID'",
                        (order["event_slug"], order["email"])).fetchone():
            return "This email already has a ticket. Nothing was charged."
        conn.execute("UPDATE orders SET status='PAID', method=?, ticket_code=? WHERE id=?",
                     (method, "IGN-" + secrets.token_hex(5).upper(), order["id"]))
    return None


app = create_app()
