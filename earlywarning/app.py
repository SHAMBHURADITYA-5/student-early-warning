"""The web app.

    python -m earlywarning.seed --demo
    uvicorn --factory earlywarning.app:create_app
"""

# No `from __future__ import annotations` here: FastAPI must be able to see Con and User below.
import csv
import hmac
import io
import os
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import date, datetime
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import store

HERE = Path(__file__).parent
COOKIE = "session"
LISTS = {
    "struggling": ("Still here, struggling", "Logging in, but the model thinks they may fail or leave."),
    "quiet": ("Gone quiet", "No activity for two weeks of term. No model needed. Most recent first."),
}


def safe_cell(value: object) -> str:
    """Stop a spreadsheet from running a note that starts like a formula."""
    text = str(value if value is not None else "")
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def create_app(db: Path | str | None = None) -> FastAPI:
    path = str(db or os.environ.get("EARLYWARNING_DB", "earlywarning.db"))
    store.create(path)
    app = FastAPI(title="Early warning", docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    pages = Jinja2Templates(directory=HERE / "templates")
    pages.env.filters["day"] = lambda t: datetime.fromtimestamp(t).strftime("%d %b %Y, %H:%M")
    pages.env.globals.update(outcomes=store.OUTCOMES, lists=LISTS)

    @app.middleware("http")
    async def headers(request: Request, call_next):
        r = await call_next(request)
        r.headers["Content-Security-Policy"] = (
            "default-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'"
        )
        r.headers["X-Content-Type-Options"] = "nosniff"
        r.headers["Referrer-Policy"] = "same-origin"
        if not request.url.path.startswith("/static"):
            r.headers["Cache-Control"] = "no-store"  # student records stay out of shared computers
        return r

    def get_con() -> Iterator[sqlite3.Connection]:
        with closing(store.connect(path)) as con, con:
            yield con

    Con = Annotated[sqlite3.Connection, Depends(get_con)]

    def get_user(request: Request, con: Con) -> sqlite3.Row:
        user = store.session_user(con, request.cookies.get(COOKIE))
        if user is None:
            raise HTTPException(303, headers={"Location": "/login"})
        return user

    User = Annotated[sqlite3.Row, Depends(get_user)]

    def check_form(user: User, csrf: Annotated[str, Form()] = "") -> None:
        if not hmac.compare_digest(csrf.encode(), user["csrf"].encode()):
            raise HTTPException(403, "This form has expired. Go back and try again.")

    Checked = Depends(check_form)

    @app.get("/login", response_class=HTMLResponse)
    def login_page(request: Request):
        return pages.TemplateResponse(request, "login.html", {"user": None})

    @app.post("/login")
    def login(request: Request, con: Con, name: Annotated[str, Form()], password: Annotated[str, Form()]):
        try:
            token = store.log_in(con, name, password)
            error, status = "That name and password don't match.", 401
        except store.TooManyTries:
            token, error, status = None, "Too many tries. Wait ten minutes.", 429
        con.commit()  # before replying, or the next page could load first
        if token is None:
            ctx = {"user": None, "error": error}
            return pages.TemplateResponse(request, "login.html", ctx, status_code=status)
        r = RedirectResponse("/", 303)
        r.set_cookie(
            COOKIE, token, httponly=True, samesite="lax", max_age=store.SESSION_HOURS * 3600,
            secure=os.environ.get("EARLYWARNING_HTTPS") == "1",
        )
        return r

    @app.post("/logout", dependencies=[Checked])
    def logout(request: Request, con: Con, user: User):
        con.execute("DELETE FROM sessions WHERE token = ?", (store.digest(request.cookies[COOKIE]),))
        store.audit(con, user["name"], "logout", "")
        con.commit()
        r = RedirectResponse("/login", 303)
        r.delete_cookie(COOKIE)
        return r

    @app.get("/", response_class=HTMLResponse)
    def home(
        request: Request, con: Con, user: User, which: str = "struggling", course: str = "",
        all: bool = False,
    ):
        if which not in LISTS:
            raise HTTPException(404)
        counts = {k: len(store.on_list(con, user, k, course or None, True)) for k in LISTS}
        ctx = {
            "user": user, "which": which, "course": course, "all": all, "counts": counts,
            "courses": store.courses(con, user),
            "students": store.on_list(con, user, which, course or None, not all),
        }
        return pages.TemplateResponse(request, "home.html", ctx)

    @app.get("/student/{student_id}", response_class=HTMLResponse)
    def student(request: Request, con: Con, user: User, student_id: int):
        s = store.one_student(con, user, student_id)
        if s is None:
            raise HTTPException(404)
        store.audit(con, user["name"], "viewed student", f"{s['student']} {s['course']}")
        return pages.TemplateResponse(request, "student.html", {"user": user, "s": s})

    @app.post("/student/{student_id}/call", dependencies=[Checked])
    def record_call(
        con: Con, user: User, student_id: int, outcome: Annotated[str, Form()],
        note: Annotated[str, Form()] = "",
    ):
        s = store.one_student(con, user, student_id)
        if s is None:
            raise HTTPException(404)
        if outcome not in store.OUTCOMES or len(note) > 1000:
            raise HTTPException(422, "Pick an outcome, and keep the note under 1,000 characters.")
        con.execute(
            """INSERT INTO calls (student_id, user_id, at, outcome, note)
               VALUES (?, ?, strftime('%s', 'now'), ?, ?)""",
            (student_id, user["id"], outcome, note.strip()),
        )
        store.audit(con, user["name"], "recorded call", f"{s['student']} {s['course']}: {outcome}")
        con.commit()
        return RedirectResponse(f"/student/{student_id}", 303)

    @app.get("/export.csv")
    def export(con: Con, user: User, which: str = "struggling", course: str = ""):
        if which not in LISTS:
            raise HTTPException(404)
        rows = store.on_list(con, user, which, course or None, False)
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(["student", "course", "reasons", "last outcome"])
        for s in rows:
            cells = (s["student"], s["course"], "; ".join(s["reasons"]), s["outcome"])
            w.writerow([safe_cell(v) for v in cells])
        store.audit(con, user["name"], "exported list", f"{which} {course or 'all'}: {len(rows)}")
        return Response(
            out.getvalue(),
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{which}.csv"'},
        )

    @app.get("/audit", response_class=HTMLResponse)
    def audit_page(request: Request, con: Con, user: User):
        if user["role"] != "admin":
            raise HTTPException(404)
        rows = con.execute("SELECT * FROM audit ORDER BY id DESC LIMIT 200").fetchall()
        return pages.TemplateResponse(request, "audit.html", {"user": user, "rows": rows})

    def check_admin(user: User) -> None:
        if user["role"] != "admin":
            raise HTTPException(404)

    Admin = Depends(check_admin)

    @app.get("/breaks", response_class=HTMLResponse, dependencies=[Admin])
    def breaks_page(request: Request, con: Con, user: User):
        return pages.TemplateResponse(request, "breaks.html", {"user": user, "breaks": store.breaks(con)})

    @app.post("/breaks", dependencies=[Admin, Checked])
    def add_break(con: Con, user: User, first: Annotated[date, Form()], last: Annotated[date, Form()]):
        try:
            store.add_break(con, first, last)
        except ValueError as e:
            raise HTTPException(422, str(e)) from None
        store.audit(con, user["name"], "added break", f"{first} to {last}")
        con.commit()
        return RedirectResponse("/breaks", 303)

    @app.post("/breaks/{break_id}/delete", dependencies=[Admin, Checked])
    def delete_break(con: Con, user: User, break_id: int):
        row = con.execute("SELECT * FROM breaks WHERE id = ?", (break_id,)).fetchone()
        if row is None:
            raise HTTPException(404)
        con.execute("DELETE FROM breaks WHERE id = ?", (break_id,))
        store.audit(con, user["name"], "deleted break", f"{row['first_day']} to {row['last_day']}")
        con.commit()
        return RedirectResponse("/breaks", 303)

    return app
