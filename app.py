"""Mathematics Debugging Challenge - Flask web application.

    python app.py            start the website
"""
import csv
import difflib
import io
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from functools import wraps
from pathlib import Path

from flask import (Flask, Response, abort, flash, g, jsonify, redirect,
                   render_template, request, send_file, session, url_for)
from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

import database
import evaluator

BASE_DIR = Path(__file__).resolve().parent


def load_env_file(path=BASE_DIR / ".env"):
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def secret_key():
    if os.environ.get("SECRET_KEY"):
        return os.environ["SECRET_KEY"]
    path = database.database_path().parent / "secret_key"
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(path, "x", encoding="utf-8") as handle:
            handle.write(secrets.token_hex(32))
    except FileExistsError:
        pass
    return path.read_text(encoding="utf-8").strip()


def flag(name):
    return os.environ.get(name, "0").strip().lower() in ("1", "true", "yes")


MAX_CODE_LENGTH = 10_000
EXAM_DURATION_SECONDS = 60 * 60
YEARS = ("I", "II", "III", "IV")
SECTIONS = ("A", "B", "C", "D", "E")
ENROLMENT = re.compile(r"^[A-Z0-9][A-Z0-9/_-]{2,19}$")
NAME = re.compile(r"^[^\W\d_](?:[^\W\d_]|[ .'\-\u0900-\u0D7F]){1,59}$")
STATUS_LABELS = {
    "correct": "Correct", "incorrect": "Wrong output", "syntax_error": "Syntax error",
    "runtime_error": "Runtime error", "timeout": "Timed out", "memory": "Memory limit",
    "output_limit": "Too much output",
}


def create_app():
    load_env_file()
    app = Flask(__name__)
    database.init_db()
    staff_user = os.environ.get("STAFF_USERNAME", "").strip()
    staff_pass = os.environ.get("STAFF_PASSWORD", "")
    if staff_user and len(staff_pass) >= 8:
        conn = database.connect()
        try:
            if not conn.execute("SELECT 1 FROM staff").fetchone():
                database.set_staff(staff_user, staff_pass)
        finally:
            conn.close()
    app.config.update(
        SECRET_KEY=secret_key(),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=flag("HTTPS"),
        SESSION_COOKIE_NAME="mdc_session",
        PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
        MAX_CONTENT_LENGTH=64 * 1024,
    )
    if flag("BEHIND_PROXY"):
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
    register_routes(app)
    return app


# ---------------------------------------------------------------- helpers

def db():
    if "db" not in g:
        g.db = database.connect()
    return g.db


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    return session["csrf"]


def current_student():
    student_id = session.get("student_id")
    if not student_id:
        return None
    row = db().execute("SELECT * FROM students WHERE id = ?", (student_id,)).fetchone()
    # The key changes when staff allow re-entry, which signs out the old browser.
    if row is None or row["session_key"] != session.get("student_key"):
        session.pop("student_id", None)
        session.pop("student_key", None)
        return None
    return row


def solved_count(student_id):
    return db().execute(
        "SELECT COUNT(*) FROM submissions WHERE student_id = ? AND submitted = 1",
        (student_id,)).fetchone()[0]


def question_total():
    return db().execute("SELECT COUNT(*) FROM questions").fetchone()[0]


def current_question(student_id):
    """The first question this student has not yet solved, or None."""
    return db().execute(
        """SELECT * FROM questions WHERE number NOT IN
             (SELECT question_number FROM submissions WHERE student_id = ? AND submitted = 1)
           ORDER BY number LIMIT 1""", (student_id,)).fetchone()


def next_page(student):
    if student["completed_at"]:
        return url_for("complete")
    if student["started_at"]:
        return url_for("question")
    return url_for("instructions")


def student_page(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        g.student = current_student()
        if g.student is None:
            if request.path.startswith("/api/"):
                return jsonify(message="Your session has ended. Reload the page."), 401
            return redirect(url_for("home"))
        return view(*args, **kwargs)
    return wrapper


def staff_page(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        staff_id = session.get("staff_id")
        g.staff = staff_id and db().execute(
            "SELECT id, username FROM staff WHERE id = ?", (staff_id,)).fetchone()
        if not g.staff:
            return redirect(url_for("staff_login"))
        return view(*args, **kwargs)
    return wrapper


_failed_logins = {}
_running = set()
_running_lock = threading.Lock()


def too_many_attempts(address):
    recent = [t for t in _failed_logins.get(address, []) if time.time() - t < 300]
    _failed_logins[address] = recent
    return len(recent) >= 8


def similarity(original, submitted):
    """Percentage of the original program that survived, to help staff spot rewrites."""
    return round(100 * difflib.SequenceMatcher(None, original, submitted, autojunk=False).ratio())


# ---------------------------------------------------------------- routes

def register_routes(app):

    @app.teardown_appcontext
    def close_db(_error):
        connection = g.pop("db", None)
        if connection is not None:
            connection.close()

    @app.before_request
    def check_csrf():
        if request.method == "POST":
            sent = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token", "")
            expected = session.get("csrf", "")
            if not expected or not secrets.compare_digest(sent.encode(), expected.encode()):
                if request.path.startswith("/api/"):
                    return jsonify(message="Your page is out of date. Reload and try again."), 400
                abort(400, "This form has expired. Go back, reload the page and try again.")

    @app.after_request
    def security_headers(response):
        google_csp = " https://accounts.google.com" if os.environ.get("GOOGLE_CLIENT_ID", "").strip() else ""
        response.headers["Content-Security-Policy"] = (
            f"default-src 'self'; script-src 'self'{google_csp}; "
            f"frame-src 'self'{google_csp}; connect-src 'self'{google_csp}; "
            "img-src 'self' data: https:; object-src 'none'; "
            "base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "same-origin"
        if request.endpoint != "static":
            response.headers["Cache-Control"] = "no-store"
        return response

    app.jinja_env.globals.update(csrf_token=csrf_token, status_labels=STATUS_LABELS)

    @app.template_filter("localtime")
    def localtime(value):
        if not value:
            return "—"
        offset = timedelta(minutes=int(os.environ.get("TIMEZONE_OFFSET_MINUTES") or 330))
        shifted = datetime.strptime(value, "%Y-%m-%d %H:%M:%S") + offset
        return shifted.strftime("%d %b %Y, %I:%M:%S %p")

    # ----- student pages

    @app.get("/")
    def home():
        student = current_student()
        if student:
            return redirect(next_page(student))
        google_client_id = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
        values = {}
        if session.get("google_name"):
            values["full_name"] = session["google_name"]
        values["year"] = "I"
        return render_template(
            "student_details.html",
            errors={},
            values=values,
            years=YEARS,
            sections=SECTIONS,
            google_client_id=google_client_id,
            google_email=session.get("google_email", ""),
        )

    @app.post("/api/google-auth")
    def google_auth():
        google_client_id = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
        if not google_client_id:
            return jsonify(message="Google Sign-In is not configured."), 400
        data = request.get_json(silent=True) or {}
        credential = data.get("credential", "")
        if not credential:
            return jsonify(message="Missing Google credential."), 400
        try:
            url = "https://oauth2.googleapis.com/tokeninfo?id_token=" + urllib.parse.quote(credential)
            with urllib.request.urlopen(url, timeout=8) as resp:
                info = json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, ValueError):
            return jsonify(message="Could not verify Google sign-in. Try again."), 401
        if info.get("aud") != google_client_id or info.get("email_verified") != "true":
            return jsonify(message="Invalid Google account token."), 401
        session["google_email"] = info.get("email", "")
        session["google_name"] = info.get("name", "")
        return jsonify(ok=True, email=session["google_email"], name=session["google_name"])

    @app.post("/register")
    def register():
        student = current_student()
        if student:
            return redirect(next_page(student))
        fields = ("full_name", "enrolment", "department", "year", "section")
        values = {f: " ".join(request.form.get(f, "").split()) for f in fields}
        values["enrolment"] = values["enrolment"].replace(" ", "").upper()
        values["section"] = values["section"].upper()
        errors = {}
        if not NAME.match(values["full_name"]):
            errors["full_name"] = "Enter your full name (letters, spaces, dots; 2 to 60 characters)."
        if not ENROLMENT.match(values["enrolment"]):
            errors["enrolment"] = "Enter a valid enrolment number (3 to 20 letters or digits)."
        if not 2 <= len(values["department"]) <= 60:
            errors["department"] = "Enter your department."
        if values["year"] not in YEARS:
            errors["year"] = "Choose your year."
        if values["section"] not in SECTIONS:
            errors["section"] = "Choose your section."
        if errors:
            return render_template(
                "student_details.html",
                errors=errors,
                values=values,
                years=YEARS,
                sections=SECTIONS,
                google_client_id=os.environ.get("GOOGLE_CLIENT_ID", "").strip(),
                google_email=session.get("google_email", ""),
            ), 400

        key = secrets.token_hex(16)
        google_email = session.get("google_email", "")
        connection = db()
        try:
            with connection:
                student_id = connection.execute(
                    """INSERT INTO students (full_name, enrolment, department, year, section,
                                             registered_at, session_key, google_email)
                       VALUES (:full_name, :enrolment, :department, :year, :section, :at, :key, :google_email)""",
                    {**values, "at": database.now(), "key": key, "google_email": google_email}).lastrowid
        except database.sqlite3.IntegrityError:
            # Already registered. Staff may have allowed this student to come back.
            with connection:
                updated = connection.execute(
                    """UPDATE students SET session_key = ?, allow_reentry = 0
                       WHERE enrolment = ? AND allow_reentry = 1 AND lower(full_name) = lower(?)""",
                    (key, values["enrolment"], values["full_name"])).rowcount
            if not updated:
                errors["enrolment"] = (
                    "This enrolment number is already registered. If it is yours and you were "
                    "disconnected, ask the staff coordinator to allow re-entry.")
                return render_template(
                    "student_details.html",
                    errors=errors,
                    values=values,
                    years=YEARS,
                    sections=SECTIONS,
                    google_client_id=os.environ.get("GOOGLE_CLIENT_ID", "").strip(),
                    google_email=session.get("google_email", ""),
                ), 409
            student_id = connection.execute(
                "SELECT id FROM students WHERE enrolment = ?",
                (values["enrolment"],)).fetchone()[0]

        session.pop("csrf", None)
        session.permanent = True
        session["student_id"] = student_id
        session["student_key"] = key
        return redirect(url_for("instructions"))

    @app.get("/instructions")
    @student_page
    def instructions():
        if g.student["completed_at"]:
            return redirect(url_for("complete"))
        return render_template("instructions.html", student=g.student, total=question_total())

    @app.post("/start")
    @student_page
    def start():
        with db():
            db().execute("UPDATE students SET started_at = ? WHERE id = ? AND started_at IS NULL",
                         (database.now(), g.student["id"]))
        return redirect(url_for("question"))

    def remaining_seconds(student):
        if not student or not student["started_at"]:
            return EXAM_DURATION_SECONDS
        started = datetime.strptime(student["started_at"], "%Y-%m-%d %H:%M:%S")
        now_utc = datetime.strptime(database.now(), "%Y-%m-%d %H:%M:%S")
        elapsed = int((now_utc - started).total_seconds())
        return max(0, EXAM_DURATION_SECONDS - elapsed)

    def finish_if_expired(student):
        if student["completed_at"]:
            return True
        if remaining_seconds(student) <= 0:
            with db():
                db().execute(
                    "UPDATE students SET completed_at = ? WHERE id = ? AND completed_at IS NULL",
                    (database.now(), student["id"]),
                )
            return True
        return False

    @app.get("/question")
    @student_page
    def question():
        if not g.student["started_at"]:
            return redirect(url_for("instructions"))
        if finish_if_expired(g.student):
            return redirect(url_for("complete"))
        row = current_question(g.student["id"])
        if row is None:
            return redirect(url_for("complete"))
        key = (g.student["id"], row["number"])
        draft = db().execute(
            "SELECT source_code FROM drafts WHERE student_id = ? AND question_number = ?",
            key).fetchone()
        code = draft["source_code"] if draft else row["buggy_code"]
        passed = db().execute(
            """SELECT id, source_code, actual_output FROM submissions
               WHERE student_id = ? AND question_number = ? AND status = 'correct'
               ORDER BY id DESC LIMIT 1""", key).fetchone()
        if passed and passed["source_code"] != code:
            passed = None
        # Only these fields ever reach the student's browser. No answers.
        public = {k: row[k] for k in
                  ("number", "title", "difficulty", "marks", "task", "buggy_code")}
        return render_template(
            "question.html", student=g.student, q=public, code=code, passed=passed,
            total=question_total(), solved=solved_count(g.student["id"]),
            remaining_seconds=remaining_seconds(g.student))

    # ----- student API

    def read_code():
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or not isinstance(data.get("code"), str) \
                or type(data.get("question")) is not int:
            abort(400)
        code = data["code"].replace("\r\n", "\n")
        if len(code) > MAX_CODE_LENGTH:
            abort(413)
        return data, code

    def wrong_question(number):
        row = current_question(g.student["id"]) if g.student["started_at"] else None
        if row is None or row["number"] != number:
            return None
        return row

    def save_draft(student_id, number, code):
        db().execute(
            """INSERT INTO drafts VALUES (?, ?, ?, ?)
               ON CONFLICT(student_id, question_number)
               DO UPDATE SET source_code = excluded.source_code, saved_at = excluded.saved_at""",
            (student_id, number, code, database.now()))

    @app.post("/api/tab-switch")
    @student_page
    def api_tab_switch():
        with db():
            db().execute(
                "UPDATE students SET tab_switches = tab_switches + 1 WHERE id = ?",
                (g.student["id"],),
            )
            row = db().execute(
                "SELECT tab_switches FROM students WHERE id = ?", (g.student["id"],)
            ).fetchone()
        return jsonify(ok=True, count=row["tab_switches"] if row else 1)

    @app.post("/api/draft")
    @student_page
    def api_draft():
        data, code = read_code()
        if not wrong_question(data["question"]):
            return jsonify(message="This is not your current question."), 409
        with db():
            save_draft(g.student["id"], data["question"], code)
        return jsonify(saved=True)

    @app.post("/api/run")
    @student_page
    def api_run():
        if finish_if_expired(g.student):
            return jsonify(message="Time is up! Your 60-minute test has ended.", next=url_for("complete")), 403
        data, code = read_code()
        row = wrong_question(data["question"])
        if not row:
            return jsonify(message="This is not your current question. Reload the page."), 409
        student_id = g.student["id"]
        with _running_lock:
            if student_id in _running:
                return jsonify(message="Your previous run is still going. Please wait."), 429
            _running.add(student_id)
        try:
            with db():
                save_draft(student_id, row["number"], code)
            try:
                result = evaluator.run_code(code)
            except evaluator.RunnerBusy:
                return jsonify(message="The code runner is busy. Please press Run again."), 503
            except evaluator.RunnerUnavailable as error:
                app.logger.error("Sandbox unavailable: %s", error)
                return jsonify(message="The code runner is not available. "
                                       "Please tell the staff coordinator."), 503
            passed = evaluator.is_correct(result, row["expected_output"])
            status = result.status
            if status == "ok":
                status = "correct" if passed else "incorrect"
            error = result.stderr.replace('"<stdin>"', '"your_code.py"')
            with db():
                run_id = db().execute(
                    """INSERT INTO submissions (student_id, question_number, source_code,
                           actual_output, error_output, status, run_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (student_id, row["number"], code, result.stdout, error, status,
                     database.now())).lastrowid
        finally:
            with _running_lock:
                _running.discard(student_id)
        messages = {
            "correct": "Correct! Your output matches. You can submit your answer.",
            "incorrect": "Your program ran, but the output is not correct. "
                         "Check the logic and formatting, then run again.",
        }
        return jsonify(
            status=status, label=STATUS_LABELS[status], passed=passed,
            output=result.stdout, error="" if passed else error,
            message=messages.get(status, "Please fix the error and run the code again."),
            run_id=run_id if passed else None)

    @app.post("/api/submit")
    @student_page
    def api_submit():
        if finish_if_expired(g.student):
            return jsonify(message="Time is up! Your 60-minute test has ended.", next=url_for("complete")), 403
        data, code = read_code()
        row = wrong_question(data["question"])
        if not row:
            return jsonify(message="This question was already submitted or is not your "
                                   "current question.", next=next_page(g.student)), 409
        student_id = g.student["id"]
        run = db().execute(
            """SELECT * FROM submissions WHERE id = ? AND student_id = ?
                 AND question_number = ? AND status = 'correct'""",
            (data.get("run_id") if type(data.get("run_id")) is int else -1,
             student_id, row["number"])).fetchone()
        if run is None or run["source_code"] != code:
            return jsonify(message="Run your code successfully before submitting."), 409
        try:
            with db():
                # Marks come from the database, never from the browser.
                db().execute(
                    """UPDATE submissions SET submitted = 1, marks_awarded = ?, submitted_at = ?
                       WHERE id = ? AND submitted = 0""",
                    (row["marks"], database.now(), run["id"]))
                if solved_count(student_id) == question_total():
                    db().execute("UPDATE students SET completed_at = ? WHERE id = ?",
                                 (database.now(), student_id))
        except database.sqlite3.IntegrityError:
            return jsonify(message="This question was already submitted."), 409
        done = current_question(student_id) is None
        return jsonify(next=url_for("complete" if done else "question"))

    @app.get("/complete")
    @student_page
    def complete():
        if not g.student["completed_at"]:
            return redirect(next_page(g.student))
        marks = None
        if flag("SHOW_MARKS_TO_STUDENTS"):
            marks = db().execute(
                """SELECT (SELECT COALESCE(SUM(marks_awarded), 0) FROM submissions
                           WHERE student_id = ?) AS scored,
                          (SELECT SUM(marks) FROM questions) AS total""",
                (g.student["id"],)).fetchone()
        return render_template("completion.html", student=g.student, marks=marks)

    @app.post("/logout")
    def logout():
        session.pop("student_id", None)
        session.pop("student_key", None)
        return redirect(url_for("home"))

    # ----- staff

    @app.route("/staff/login", methods=["GET", "POST"])
    def staff_login():
        error = None
        status = 200
        if request.method == "POST":
            address = request.remote_addr or "?"
            username = request.form.get("username", "").strip()
            password = request.form.get("password", "")[:200]
            if too_many_attempts(address):
                error, status = "Too many failed attempts. Wait five minutes.", 429
            else:
                row = db().execute("SELECT * FROM staff WHERE username = ?",
                                   (username,)).fetchone()
                stored = row["password_hash"] if row else generate_password_hash("unused")
                if check_password_hash(stored, password) and row:
                    session.pop("csrf", None)
                    session.permanent = True
                    session["staff_id"] = row["id"]
                    return redirect(url_for("staff_dashboard"))
                _failed_logins.setdefault(address, []).append(time.time())
                error, status = "Incorrect username or password.", 401
        no_staff = not db().execute("SELECT 1 FROM staff").fetchone()
        return render_template("staff_login.html", error=error, no_staff=no_staff), status

    @app.post("/staff/logout")
    def staff_logout():
        session.pop("staff_id", None)
        return redirect(url_for("staff_login"))

    @app.get("/staff")
    @staff_page
    def staff_dashboard():
        tabs = ("submissions", "results", "analytics", "answers", "download")
        tab = request.args.get("tab", "submissions")
        if tab not in tabs:
            tab = "submissions"
        stats = db().execute(
            """SELECT
                 (SELECT COUNT(*) FROM students) AS registered,
                 (SELECT COUNT(*) FROM students WHERE completed_at IS NOT NULL) AS completed,
                 (SELECT COUNT(*) FROM students
                    WHERE started_at IS NOT NULL AND completed_at IS NULL) AS in_progress,
                 (SELECT COUNT(*) FROM students WHERE started_at IS NULL) AS not_started,
                 (SELECT COUNT(*) FROM submissions WHERE submitted = 1) AS submissions,
                 (SELECT COUNT(*) FROM submissions) AS runs,
                 (SELECT COUNT(*) FROM submissions WHERE status != 'correct') AS errors
            """).fetchone()
        filters = {
            "q": request.args.get("q", "").strip()[:60],
            "question": request.args.get("question", type=int),
            "status": request.args.get("status", ""),
            "view": request.args.get("view", "latest"),
        }
        context = dict(tab=tab, stats=stats, filters=filters, staff=g.staff,
                       numbers=range(1, question_total() + 1),
                       total_marks=db().execute("SELECT SUM(marks) FROM questions").fetchone()[0],
                       sandbox_problem=evaluator.check_sandbox())
        if tab == "submissions":
            context.update(submission_rows(filters, request.args.get("page", 1, type=int)))
        elif tab == "results":
            context["students"] = result_rows(filters["q"])
        elif tab == "analytics":
            context["performance"] = performance_rows()
        elif tab == "answers":
            context["answers"] = db().execute(
                "SELECT * FROM questions WHERE ? IS NULL OR number = ? ORDER BY number",
                (filters["question"], filters["question"])).fetchall()
        return render_template("staff_dashboard.html", **context)

    def like(text):
        escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        return f"%{escaped}%"

    def submission_rows(filters, page, per_page=100):
        where, params = ["1 = 1"], []
        if filters["view"] == "submitted":
            where.append("x.submitted = 1")
        elif filters["view"] != "all":
            # One row per student and question: the accepted answer, else the last try.
            where.append("""x.id IN (SELECT id FROM (SELECT id, ROW_NUMBER() OVER (
                              PARTITION BY student_id, question_number
                              ORDER BY submitted DESC, id DESC) AS rn
                            FROM submissions) WHERE rn = 1)""")
        if filters["q"]:
            where.append("(s.full_name LIKE ? ESCAPE '\\' OR s.enrolment LIKE ? ESCAPE '\\')")
            params += [like(filters["q"])] * 2
        if filters["question"]:
            where.append("x.question_number = ?")
            params.append(filters["question"])
        if filters["status"] == "correct":
            where.append("x.status = 'correct'")
        elif filters["status"] == "incorrect":
            where.append("x.status != 'correct'")
        source = (" FROM submissions x JOIN students s ON s.id = x.student_id "
                  "JOIN questions qu ON qu.number = x.question_number WHERE "
                  + " AND ".join(where))
        count = db().execute("SELECT COUNT(*)" + source, params).fetchone()[0]
        pages = max(1, (count + per_page - 1) // per_page)
        page = min(max(page, 1), pages)
        rows = db().execute(
            "SELECT x.*, s.full_name, s.enrolment, qu.marks" + source +
            " ORDER BY x.id DESC LIMIT ? OFFSET ?",
            params + [per_page, (page - 1) * per_page]).fetchall()
        return dict(rows=rows, count=count, page=page, pages=pages,
                    offset=(page - 1) * per_page)

    def result_rows(search=""):
        # Ordered by enrolment number on purpose: this is not a leaderboard.
        return db().execute(
            """SELECT s.*, COUNT(x.id) AS solved, COALESCE(SUM(x.marks_awarded), 0) AS score
               FROM students s
               LEFT JOIN submissions x ON x.student_id = s.id AND x.submitted = 1
               WHERE s.full_name LIKE ? ESCAPE '\\' OR s.enrolment LIKE ? ESCAPE '\\'
               GROUP BY s.id ORDER BY s.enrolment""",
            (like(search), like(search))).fetchall()

    def performance_rows():
        return db().execute(
            """SELECT q.number, q.title, q.difficulty, q.marks,
                      COUNT(DISTINCT x.student_id) AS attempted,
                      COALESCE(SUM(x.submitted), 0) AS solved,
                      COUNT(x.id) AS runs,
                      COALESCE(SUM(x.status != 'correct'), 0) AS failed
               FROM questions q LEFT JOIN submissions x ON x.question_number = q.number
               GROUP BY q.number ORDER BY q.number""").fetchall()

    @app.get("/staff/api/submission/<int:submission_id>")
    @staff_page
    def staff_submission(submission_id):
        row = db().execute(
            """SELECT x.*, s.full_name, s.enrolment, q.title, q.marks, q.buggy_code,
                      q.corrected_code, q.expected_output, q.bug_type, q.explanation
               FROM submissions x JOIN students s ON s.id = x.student_id
               JOIN questions q ON q.number = x.question_number WHERE x.id = ?""",
            (submission_id,)).fetchone()
        if row is None:
            abort(404)
        data = dict(row)
        data["status_label"] = STATUS_LABELS[row["status"]]
        data["kept_percent"] = similarity(row["buggy_code"], row["source_code"])
        data["run_at"] = localtime(row["run_at"])
        data["submitted_at"] = localtime(row["submitted_at"])
        return jsonify(data)

    @app.post("/staff/students/<int:student_id>/reentry")
    @staff_page
    def staff_reentry(student_id):
        with db():
            db().execute("UPDATE students SET allow_reentry = 1, session_key = ? WHERE id = ?",
                         (secrets.token_hex(16), student_id))
        flash("Re-entry allowed. The student must fill in the registration form again with "
              "exactly the same name and enrolment number.")
        return redirect(url_for("staff_dashboard", tab="results"))

    @app.post("/staff/students/<int:student_id>/delete")
    @staff_page
    def staff_delete(student_id):
        with db():
            db().execute("DELETE FROM students WHERE id = ?", (student_id,))
        flash("The student and all their answers were deleted.")
        return redirect(url_for("staff_dashboard", tab="results"))

    # ----- downloads

    def results_table():
        numbers = [r[0] for r in db().execute("SELECT number FROM questions ORDER BY number")]
        marks = {}
        for r in db().execute(
                "SELECT student_id, question_number, marks_awarded FROM submissions "
                "WHERE submitted = 1"):
            marks[r["student_id"], r["question_number"]] = r["marks_awarded"]
        header = ["Name", "Enrolment number", "Department", "Year", "Section", "Registered",
                  "Completed", "Questions solved", "Total marks"] + [f"Q{n}" for n in numbers]
        rows = [[s["full_name"], s["enrolment"], s["department"], s["year"], s["section"],
                 localtime(s["registered_at"]), localtime(s["completed_at"]), s["solved"],
                 s["score"]] + [marks.get((s["id"], n), 0) for n in numbers]
                for s in result_rows()]
        return header, rows

    def submissions_table():
        header = ["Name", "Enrolment number", "Question", "Title", "Status", "Submitted",
                  "Marks awarded", "Run at", "Submitted at", "Submitted code",
                  "Actual output", "Error", "Expected output"]
        rows = [[r["full_name"], r["enrolment"], r["question_number"], r["title"],
                 STATUS_LABELS[r["status"]], "Yes" if r["submitted"] else "No",
                 r["marks_awarded"], localtime(r["run_at"]), localtime(r["submitted_at"]),
                 r["source_code"], r["actual_output"], r["error_output"], r["expected_output"]]
                for r in db().execute(
                    """SELECT x.*, s.full_name, s.enrolment, q.title, q.expected_output
                       FROM submissions x JOIN students s ON s.id = x.student_id
                       JOIN questions q ON q.number = x.question_number
                       ORDER BY s.enrolment, x.question_number, x.id""")]
        return header, rows

    def safe_cell(value):
        """Stop spreadsheet programs treating student text as a formula."""
        if isinstance(value, str):
            value = ILLEGAL_CHARACTERS_RE.sub("", value)
            if value.startswith(("=", "+", "-", "@", "\t", "\r")):
                value = "'" + value
        return value

    @app.get("/staff/export/<report>.<kind>")
    @staff_page
    def staff_export(report, kind):
        builders = {"results": results_table, "submissions": submissions_table}
        if kind == "csv" and report in builders:
            header, rows = builders[report]()
            text = io.StringIO()
            writer = csv.writer(text)
            writer.writerow(header)
            writer.writerows([[safe_cell(v) for v in row] for row in rows])
            return Response(
                "\ufeff" + text.getvalue(), mimetype="text/csv",
                headers={"Content-Disposition": f"attachment; filename={report}.csv"})
        if kind == "xlsx" and report == "all":
            book = Workbook()
            book.remove(book.active)
            for name, build in builders.items():
                header, rows = build()
                sheet = book.create_sheet(name.title())
                sheet.append(header)
                for row in rows:
                    sheet.append([safe_cell(v) for v in row])
                for cell in sheet[1]:
                    cell.font = Font(bold=True, color="FFFFFF")
                    cell.fill = PatternFill("solid", fgColor="4B32C3")
                for index, title in enumerate(header):
                    column = sheet.column_dimensions[sheet.cell(1, index + 1).column_letter]
                    column.width = 45 if title in ("Submitted code", "Error") else \
                        max(8, min(28, len(title) + 6))
                for line in sheet.iter_rows(min_row=2):
                    for cell in line:
                        cell.alignment = Alignment(vertical="top", wrap_text=True)
                sheet.freeze_panes = "C2"
            data = io.BytesIO()
            book.save(data)
            data.seek(0)
            return send_file(
                data, as_attachment=True, download_name="challenge-results.xlsx",
                mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        abort(404)


if __name__ == "__main__":
    application = create_app()
    host = os.environ.get("HOST") or "0.0.0.0"
    port = int(os.environ.get("PORT") or 5000)
    problem = evaluator.check_sandbox()
    if problem:
        print(f"\nWARNING: {problem}\n")
    print(f"Students:  http://localhost:{port}/\nStaff:     http://localhost:{port}/staff/login")
    try:
        from waitress import serve
    except ImportError:
        print("Waitress is not installed (pip install waitress); using Flask's server.")
        application.run(host=host, port=port, threaded=True)
    else:
        serve(application, host=host, port=port, threads=100,
              connection_limit=1000, channel_timeout=120)
