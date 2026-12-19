import re
from contextlib import closing
from datetime import date

import pytest
from fastapi.testclient import TestClient

from earlywarning import store
from earlywarning.app import create_app, safe_cell
from earlywarning.seed import demo_students

PASSWORD = "test-only-password"


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "t.db"
    store.create(path)
    with closing(store.connect(path)) as con, con:
        store.load_students(con, demo_students())
        store.add_user(con, "pat", PASSWORD, "tutor", ["Python"])
        store.add_user(con, "boss", PASSWORD, "admin")
    return path


@pytest.fixture
def query(db):
    def run(sql, *args):
        with closing(store.connect(db)) as con:
            return con.execute(sql, args).fetchall()

    return run


@pytest.fixture
def client(db):
    return TestClient(create_app(db), follow_redirects=False)


def log_in(client, name="pat"):
    r = client.post("/login", data={"name": name, "password": PASSWORD})
    assert r.status_code == 303
    return client


def csrf(client, url="/"):
    return re.search(r'name="csrf" value="([^"]+)"', client.get(url).text).group(1)


@pytest.mark.parametrize("url", ["/", "/student/1", "/export.csv", "/audit", "/breaks"])
def test_nothing_is_visible_without_logging_in(client, url):
    r = client.get(url)
    assert r.status_code == 303 and r.headers["location"] == "/login"


def test_made_up_session_is_refused(client):
    client.cookies.set("session", "guess")
    assert client.get("/").status_code == 303


def test_wrong_password_locks_the_name_after_five_tries(client):
    bad = {"name": "pat", "password": "wrong"}
    assert [client.post("/login", data=bad).status_code for _ in range(6)] == [401] * 5 + [429]
    assert client.post("/login", data={"name": "pat", "password": PASSWORD}).status_code == 429


def test_lock_ends_after_ten_minutes(db):
    with closing(store.connect(db)) as con:
        for _ in range(5):
            store.log_in(con, "pat", "wrong", now=1000)
        with pytest.raises(store.TooManyTries):
            store.log_in(con, "pat", PASSWORD, now=1500)
        assert store.log_in(con, "pat", PASSWORD, now=1601)


def test_tutor_sees_only_their_own_course(client, query):
    log_in(client)
    for which in ("struggling", "quiet"):
        page = client.get(f"/?which={which}").text
        assert "Python</td>" in page and "Statistics</td>" not in page
        assert "Statistics" not in client.get(f"/export.csv?which={which}&course=Statistics").text
    other = query("SELECT id FROM students WHERE course = 'Statistics'")[0][0]
    assert client.get(f"/student/{other}").status_code == 404
    form = {"csrf": csrf(client), "outcome": "reached"}
    assert client.post(f"/student/{other}/call", data=form).status_code == 404
    assert query("SELECT count(*) FROM calls")[0][0] == 0


def test_admin_sees_every_course_and_the_log_but_a_tutor_does_not(client, db):
    log_in(client)
    assert client.get("/audit").status_code == 404
    boss = log_in(TestClient(create_app(db), follow_redirects=False), "boss")
    assert "Statistics</td>" in boss.get("/").text
    assert "login" in boss.get("/audit").text


def test_recording_a_call_takes_the_student_off_the_list(client, query):
    log_in(client)
    sid = query("SELECT id FROM students WHERE course = 'Python' AND list = 'quiet'")[0][0]
    link = f'href="/student/{sid}"'
    assert link in client.get("/?which=quiet").text
    form = {"csrf": csrf(client), "outcome": "reached", "note": "<script>alert(1)</script>"}
    assert client.post(f"/student/{sid}/call", data=form).status_code == 303
    assert link not in client.get("/?which=quiet").text
    assert link in client.get("/?which=quiet&all=true").text
    page = client.get(f"/student/{sid}").text
    assert "&lt;script&gt;" in page and "<script>" not in page


def test_no_answer_keeps_the_student_on_the_list(client, query):
    log_in(client)
    sid = query("SELECT id FROM students WHERE course = 'Python' AND list = 'quiet'")[0][0]
    client.post(f"/student/{sid}/call", data={"csrf": csrf(client), "outcome": "no_answer"})
    assert f'href="/student/{sid}"' in client.get("/?which=quiet").text


@pytest.mark.parametrize("token", ["", "forged", "naïve"])
def test_forged_forms_are_refused(client, query, token):
    log_in(client)
    sid = query("SELECT id FROM students WHERE course = 'Python'")[0][0]
    r = client.post(f"/student/{sid}/call", data={"csrf": token, "outcome": "reached"})
    assert r.status_code == 403
    assert query("SELECT count(*) FROM calls")[0][0] == 0


def test_bad_outcome_and_long_note_are_refused(client, query):
    log_in(client)
    sid = query("SELECT id FROM students WHERE course = 'Python'")[0][0]
    for extra in ({"outcome": "hacked"}, {"outcome": "reached", "note": "x" * 1001}):
        r = client.post(f"/student/{sid}/call", data={"csrf": csrf(client), **extra})
        assert r.status_code == 422


def test_opening_a_record_is_logged(client, query):
    log_in(client)
    sid, student = query("SELECT id, student FROM students WHERE course = 'Python'")[0]
    client.get(f"/student/{sid}")
    rows = query("SELECT who, detail FROM audit WHERE action = 'viewed student'")
    assert [tuple(r) for r in rows] == [("pat", f"{student} Python")]


def test_logging_out_ends_the_session(client):
    log_in(client)
    token = client.cookies["session"]
    client.post("/logout", data={"csrf": csrf(client)})
    client.cookies.set("session", token)
    assert client.get("/").status_code == 303


def test_database_holds_no_passwords_or_session_tokens(client, query):
    log_in(client)
    assert PASSWORD not in str([tuple(r) for r in query("SELECT * FROM users")])
    tokens = [r["token"] for r in query("SELECT token FROM sessions")]
    assert tokens and client.cookies["session"] not in tokens


def test_pages_are_not_cached_or_framed(client):
    r = log_in(client).get("/")
    assert r.headers["cache-control"] == "no-store"
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]


def test_short_passwords_are_refused(db):
    with closing(store.connect(db)) as con, pytest.raises(ValueError):
        store.add_user(con, "x", "short", "tutor")


def test_spreadsheet_formulas_are_defused():
    assert safe_cell("=HYPERLINK(1)") == "'=HYPERLINK(1)"
    assert safe_cell("S1001") == "S1001" and safe_cell(None) == ""


def test_reloading_students_keeps_the_call_history(client, db, query):
    log_in(client)
    sid = query("SELECT id FROM students WHERE course = 'Python'")[0][0]
    client.post(f"/student/{sid}/call", data={"csrf": csrf(client), "outcome": "fine"})
    with closing(store.connect(db)) as con, con:
        store.load_students(con, demo_students())
    assert query("SELECT count(*) FROM students")[0][0] == 240
    assert query("SELECT student_id FROM calls")[0][0] == sid


FIRST_DAY_BACK = date(2026, 1, 5)
CHRISTMAS = {"first": "2025-12-20", "last": "2026-01-04"}


@pytest.fixture
def after_christmas(db):
    """Two silent students on the first day back: one until the break, one since long before it."""
    two = demo_students().query("course == 'Python' and active_days_14 == 0").head(2)
    two = two.assign(student=["holiday", "gone"], days_quiet=[17, 35])  # last seen 19 and 1 December
    with closing(store.connect(db)) as con, con:
        con.execute("DELETE FROM students")
        store.load_students(con, two, FIRST_DAY_BACK)
    return TestClient(create_app(db), follow_redirects=False)


def test_student_active_up_to_the_break_is_not_listed_on_the_first_day_back(after_christmas, query):
    boss = log_in(after_christmas, "boss")
    page = boss.get("/?which=quiet").text
    assert ">holiday</a>" in page and ">gone</a>" in page

    form = {"csrf": csrf(boss), **CHRISTMAS}
    assert boss.post("/breaks", data=form).status_code == 303
    page = boss.get("/?which=quiet").text
    assert ">holiday</a>" not in page and ">gone</a>" in page
    assert "Gone quiet <b>1</b>" in page
    assert "holiday" not in boss.get("/export.csv?which=quiet").text
    sid = query("SELECT id FROM students WHERE student = 'holiday'")[0][0]
    assert "for only 1 day of term" in boss.get(f"/student/{sid}").text

    bid = query("SELECT id FROM breaks")[0][0]
    assert boss.post(f"/breaks/{bid}/delete", data={"csrf": csrf(boss)}).status_code == 303
    assert ">holiday</a>" in boss.get("/?which=quiet").text


def test_only_an_admin_can_change_breaks(client, query):
    log_in(client)
    assert client.get("/breaks").status_code == 404
    assert client.post("/breaks", data={"csrf": csrf(client), **CHRISTMAS}).status_code == 404
    assert client.post("/breaks/1/delete", data={"csrf": csrf(client)}).status_code == 404
    assert query("SELECT count(*) FROM breaks")[0][0] == 0


@pytest.mark.parametrize(
    "form, status",
    [
        ({"csrf": "forged"}, 403),
        ({"last": "2025-12-01"}, 422),
        ({"last": "2062-01-04"}, 422),
        ({"first": "soon"}, 422),
    ],
)
def test_bad_breaks_are_refused(client, query, form, status):
    log_in(client, "boss")
    good = {"csrf": csrf(client), **CHRISTMAS}
    assert client.post("/breaks", data={**good, **form}).status_code == status
    assert query("SELECT count(*) FROM breaks")[0][0] == 0


def test_overlapping_breaks_are_counted_once():
    holidays = [
        {"first_day": "2025-12-20", "last_day": "2026-01-02"},
        {"first_day": "2025-12-30", "last_day": "2026-01-04"},
        {"first_day": "2026-01-05", "last_day": "2026-01-09"},
    ]
    assert store.term_days_quiet(17, "2026-01-04", holidays) == 1
    assert store.term_days_quiet(17, "2026-01-04", []) == 17
    assert store.term_days_quiet(17, None, holidays) == 17


def test_database_made_before_breaks_still_opens(tmp_path):
    path = tmp_path / "old.db"
    store.create(path)
    with closing(store.connect(path)) as con, con:
        con.execute("ALTER TABLE students DROP COLUMN as_of")
        con.execute("DROP TABLE breaks")
    store.create(path)
    with closing(store.connect(path)) as con, con:
        assert store.load_students(con, demo_students()) == 240
        assert store.breaks(con) == []
