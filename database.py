"""SQLite storage for the Mathematics Debugging Challenge.

Command line (run from the project folder):

    python database.py create-staff        set up or change the staff account
    python database.py reset-competition   back up, then delete all student data
    python database.py backup              copy the database to data/backups/
"""
import getpass
import json
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

from werkzeug.security import generate_password_hash

BASE_DIR = Path(__file__).resolve().parent
QUESTIONS_FILE = BASE_DIR / "data" / "questions.json"

SCHEMA = """
CREATE TABLE IF NOT EXISTS students (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    full_name     TEXT NOT NULL,
    enrolment     TEXT NOT NULL UNIQUE,
    department    TEXT NOT NULL,
    year          TEXT NOT NULL,
    section       TEXT NOT NULL,
    registered_at TEXT NOT NULL,
    started_at    TEXT,
    completed_at  TEXT,
    session_key   TEXT NOT NULL,
    allow_reentry INTEGER NOT NULL DEFAULT 0,
    google_email  TEXT NOT NULL DEFAULT '',
    tab_switches  INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS questions (
    number          INTEGER PRIMARY KEY,
    title           TEXT NOT NULL,
    difficulty      TEXT NOT NULL,
    marks           INTEGER NOT NULL,
    task            TEXT NOT NULL,
    buggy_code      TEXT NOT NULL,
    expected_output TEXT NOT NULL,
    corrected_code  TEXT NOT NULL,
    bug_type        TEXT NOT NULL,
    explanation     TEXT NOT NULL,
    symptom         TEXT NOT NULL
);
-- Every "Run Code" is one row. The row the student submits has submitted = 1.
CREATE TABLE IF NOT EXISTS submissions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id      INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
    question_number INTEGER NOT NULL REFERENCES questions(number),
    source_code     TEXT NOT NULL,
    actual_output   TEXT NOT NULL,
    error_output    TEXT NOT NULL,
    status          TEXT NOT NULL,
    submitted       INTEGER NOT NULL DEFAULT 0,
    marks_awarded   INTEGER NOT NULL DEFAULT 0,
    run_at          TEXT NOT NULL,
    submitted_at    TEXT
);
-- The database itself refuses a second accepted answer for the same question.
CREATE UNIQUE INDEX IF NOT EXISTS one_accepted_answer
    ON submissions(student_id, question_number) WHERE submitted = 1;
CREATE INDEX IF NOT EXISTS submissions_by_student
    ON submissions(student_id, question_number, id);
CREATE TABLE IF NOT EXISTS drafts (
    student_id      INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
    question_number INTEGER NOT NULL,
    source_code     TEXT NOT NULL,
    saved_at        TEXT NOT NULL,
    PRIMARY KEY (student_id, question_number)
);
CREATE TABLE IF NOT EXISTS staff (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    username      TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    created_at    TEXT NOT NULL
);
"""


def database_path():
    return Path(os.environ.get("DATABASE_PATH") or BASE_DIR / "data" / "challenge.db")


def now():
    """Current time in UTC, as stored in the database."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def connect(path=None):
    db = sqlite3.connect(path or database_path(), timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def init_db(path=None):
    """Create the tables and load the questions. Safe to run many times."""
    path = Path(path or database_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    questions = json.loads(QUESTIONS_FILE.read_text(encoding="utf-8"))
    db = connect(path)
    try:
        # WAL lets many students read while one is writing.
        db.execute("PRAGMA journal_mode = WAL")
        db.executescript(SCHEMA)
        existing_cols = {row[1] for row in db.execute("PRAGMA table_info(students)").fetchall()}
        if "google_email" not in existing_cols:
            db.execute("ALTER TABLE students ADD COLUMN google_email TEXT NOT NULL DEFAULT ''")
        if "tab_switches" not in existing_cols:
            db.execute("ALTER TABLE students ADD COLUMN tab_switches INTEGER NOT NULL DEFAULT 0")
        columns = list(questions[0])
        updates = ", ".join(f"{c} = excluded.{c}" for c in columns if c != "number")
        db.executemany(
            f"INSERT INTO questions ({', '.join(columns)}) "
            f"VALUES ({', '.join(':' + c for c in columns)}) "
            f"ON CONFLICT(number) DO UPDATE SET {updates}",
            questions,
        )
        db.commit()
    finally:
        db.close()


def set_staff(username, password, path=None):
    """There is exactly one staff account; this replaces it."""
    db = connect(path)
    try:
        with db:
            db.execute("DELETE FROM staff")
            db.execute(
                "INSERT INTO staff (username, password_hash, created_at) VALUES (?, ?, ?)",
                (username, generate_password_hash(password), now()),
            )
    finally:
        db.close()


def backup(path=None):
    source_path = Path(path or database_path())
    folder = source_path.parent / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    target_path = folder / f"challenge-{datetime.now():%Y%m%d-%H%M%S}.db"
    source, target = connect(source_path), sqlite3.connect(target_path)
    try:
        source.backup(target)
    finally:
        source.close()
        target.close()
    return target_path


def main(command):
    init_db()
    if command == "create-staff":
        username = input("Staff username: ").strip()
        password = getpass.getpass("Staff password (8+ characters, typing is hidden): ")
        if not username or len(password) < 8:
            raise SystemExit("A username and a password of at least 8 characters are required.")
        if password != getpass.getpass("Type the password again: "):
            raise SystemExit("The passwords do not match.")
        set_staff(username, password)
        print(f"Staff account '{username}' is ready. Sign in at /staff/login")
    elif command == "reset-competition":
        if input("Type DELETE to remove every student and submission: ") != "DELETE":
            raise SystemExit("Nothing was changed.")
        print(f"Backup saved to {backup()}")
        db = connect()
        with db:
            db.execute("DELETE FROM students")
        db.close()
        print("All student data has been removed.")
    elif command == "backup":
        print(f"Backup saved to {backup()}")
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) == 2 else "")
