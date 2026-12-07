"""The database: people, students, calls made, and a log of who looked at what."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import pandas as pd

from .reasons import reasons

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, password TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('tutor', 'admin')));
CREATE TABLE IF NOT EXISTS user_courses (
    user_id INTEGER NOT NULL REFERENCES users(id), course TEXT NOT NULL,
    PRIMARY KEY (user_id, course));
CREATE TABLE IF NOT EXISTS students (
    id INTEGER PRIMARY KEY, student TEXT NOT NULL, course TEXT NOT NULL,
    list TEXT CHECK (list IN ('struggling', 'quiet')), risk REAL, days_quiet INTEGER,
    reasons TEXT NOT NULL, weeks TEXT NOT NULL, facts TEXT NOT NULL,
    UNIQUE (student, course));
CREATE INDEX IF NOT EXISTS by_list ON students (list, course);
CREATE TABLE IF NOT EXISTS calls (
    id INTEGER PRIMARY KEY, student_id INTEGER NOT NULL REFERENCES students(id),
    user_id INTEGER NOT NULL REFERENCES users(id), at REAL NOT NULL,
    outcome TEXT NOT NULL, note TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY, at REAL NOT NULL, who TEXT NOT NULL, action TEXT NOT NULL,
    detail TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), csrf TEXT NOT NULL,
    expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS failed_logins (name TEXT NOT NULL, at REAL NOT NULL);
"""
OUTCOMES = {
    "reached": "Spoke to them",
    "no_answer": "No answer",
    "referred": "Referred to support",
    "fine": "No help needed",
}
SESSION_HOURS, MAX_FAILS, FAIL_WINDOW = 8, 5, 600


def connect(path: Path | str) -> sqlite3.Connection:
    con = sqlite3.connect(path, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


def create(path: Path | str) -> None:
    with closing(connect(path)) as con, con:
        con.executescript(SCHEMA)


# Passwords and sessions ---------------------------------------------------------------------


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    key = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"{salt.hex()}${key.hex()}"


def password_ok(password: str, stored: str) -> bool:
    salt = bytes.fromhex(stored.split("$")[0])
    return hmac.compare_digest(hash_password(password, salt), stored)


NOBODY = hash_password(secrets.token_hex(8))  # checked for unknown names, so timing tells nothing


def add_user(con, name: str, password: str, role: str, courses: list[str] = ()) -> int:
    if len(password) < 10:
        raise ValueError("passwords need at least 10 characters")
    cur = con.execute(
        "INSERT INTO users (name, password, role) VALUES (?, ?, ?)",
        (name, hash_password(password), role),
    )
    con.executemany(
        "INSERT INTO user_courses VALUES (?, ?)", [(cur.lastrowid, c) for c in courses]
    )
    return cur.lastrowid


class TooManyTries(Exception):
    pass


def log_in(con, name: str, password: str, now: float | None = None) -> str | None:
    """A session token if the password is right. Locks the name for a while after five misses."""
    now = now or time.time()
    fails = con.execute(
        "SELECT count(*) FROM failed_logins WHERE name = ? AND at > ?", (name, now - FAIL_WINDOW)
    ).fetchone()[0]
    if fails >= MAX_FAILS:
        raise TooManyTries
    user = con.execute("SELECT * FROM users WHERE name = ?", (name,)).fetchone()
    if not password_ok(password, user["password"] if user else NOBODY) or not user:
        con.execute("INSERT INTO failed_logins VALUES (?, ?)", (name, now))
        audit(con, name[:60], "failed login", "")
        return None
    con.execute("DELETE FROM failed_logins WHERE name = ?", (name,))
    token = secrets.token_urlsafe(32)
    con.execute(
        "INSERT INTO sessions VALUES (?, ?, ?, ?)",
        (digest(token), user["id"], secrets.token_urlsafe(24), now + SESSION_HOURS * 3600),
    )
    audit(con, name, "login", "")
    return token


def digest(token: str) -> str:
    """Only a hash of the session token is stored, so a leaked database can't be used to log in."""
    return hashlib.sha256(token.encode()).hexdigest()


def session_user(con, token: str | None) -> sqlite3.Row | None:
    if not token:
        return None
    return con.execute(
        """SELECT u.id, u.name, u.role, s.csrf FROM sessions s JOIN users u ON u.id = s.user_id
           WHERE s.token = ? AND s.expires > ?""",
        (digest(token), time.time()),
    ).fetchone()


def audit(con, who: str, action: str, detail: str) -> None:
    con.execute(
        "INSERT INTO audit (at, who, action, detail) VALUES (?, ?, ?, ?)",
        (time.time(), who, action, detail),
    )


# Students -----------------------------------------------------------------------------------


def load_students(con, df: pd.DataFrame) -> int:
    """Put every student on the struggling list, the quiet list, or neither."""
    class_mark = df.groupby("course")["mark"].median().to_dict()
    rows = []
    for s in df.to_dict("records"):
        quiet = s["active_days_14"] == 0
        which = "quiet" if quiet else "struggling" if s["flagged"] else None
        risk = None if pd.isna(s["risk"]) else float(s["risk"])
        facts = {
            "Assignments handed in": f"{int(s['handed_in'])} of {int(s['due'])}",
            "Average mark": "None yet" if pd.isna(s["mark"]) else f"{s['mark']:.0f}",
            "Active days, last two weeks": int(s["active_days_14"]),
        }
        rows.append(
            (
                str(s["student"]), s["course"], which, risk, int(s["days_quiet"]),
                json.dumps(reasons(s, class_mark.get(s["course"]))),
                json.dumps([int(w) for w in s["weeks"]]), json.dumps(facts),
            )
        )
    con.executemany(
        """INSERT INTO students (student, course, list, risk, days_quiet, reasons, weeks, facts)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT (student, course) DO UPDATE SET list = excluded.list, risk = excluded.risk,
               days_quiet = excluded.days_quiet, reasons = excluded.reasons,
               weeks = excluded.weeks, facts = excluded.facts""",
        rows,
    )
    return len(rows)


MAY_SEE = """(:role = 'admin' OR course IN
              (SELECT course FROM user_courses WHERE user_id = :user))"""


def courses(con, user) -> list[str]:
    q = f"SELECT DISTINCT course FROM students WHERE {MAY_SEE} ORDER BY 1"
    return [r[0] for r in con.execute(q, {"role": user["role"], "user": user["id"]})]


def on_list(con, user, which: str, course: str | None, todo_only: bool) -> list[dict]:
    """Students on one list, most urgent first, with the latest call to each."""
    rows = con.execute(
        f"""SELECT s.*, c.outcome, c.at AS called_at FROM students s
            LEFT JOIN calls c ON c.id = (SELECT max(id) FROM calls WHERE student_id = s.id)
            WHERE s.list = :which AND {MAY_SEE} AND (:course IS NULL OR s.course = :course)
              AND (NOT :todo OR c.id IS NULL OR c.outcome = 'no_answer')
            ORDER BY s.risk DESC, s.days_quiet, s.student""",
        {
            "which": which, "role": user["role"], "user": user["id"], "course": course,
            "todo": todo_only,
        },
    )
    return [{**dict(r), "reasons": json.loads(r["reasons"])} for r in rows]


def one_student(con, user, student_id: int) -> dict | None:
    """The student, or None if they don't exist or aren't this tutor's to see."""
    row = con.execute(
        f"SELECT * FROM students WHERE id = :id AND {MAY_SEE}",
        {"id": student_id, "role": user["role"], "user": user["id"]},
    ).fetchone()
    if row is None:
        return None
    out = dict(row)
    for k in ("reasons", "weeks", "facts"):
        out[k] = json.loads(out[k])
    out["calls"] = con.execute(
        """SELECT c.*, u.name FROM calls c JOIN users u ON u.id = c.user_id
           WHERE student_id = ? ORDER BY c.id DESC""",
        (student_id,),
    ).fetchall()
    return out
