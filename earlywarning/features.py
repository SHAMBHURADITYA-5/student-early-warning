"""What a college knew about each student on a given day of the course, and nothing later."""

from __future__ import annotations

from pathlib import Path

import duckdb
import pandas as pd

MARKING_DAYS = 14  # a mark isn't known the day the work is handed in
KEY = ["course", "run", "student"]

# Personal details stay out of the model. They're used only to check who gets missed.
AUDIT = ["gender", "disability", "deprived"]
FEATURES = [
    "clicks", "active_days", "pages", "days_quiet", "clicks_14", "active_days_14", "clicks_prev_14",
    "clicks_rank", "clicks_14_rank", "due", "handed_in", "missed", "late", "mark", "mark_rank",
    "past_attempts", "credits", "registered_day",
]

SQL = """
WITH info AS (
    SELECT code_module AS course, code_presentation AS run, id_student AS student,
           gender, disability, imd_band IN ('0-10%', '10-20', '10-20%', '20-30%') AS deprived,
           num_of_prev_attempts::INT AS past_attempts, studied_credits::INT AS credits,
           (final_result IN ('Fail', 'Withdrawn'))::INT AS lost
    FROM studentInfo
),
reg AS (
    SELECT code_module AS course, code_presentation AS run, id_student AS student,
           min(try_cast(date_registration AS INT)) AS registered_day,
           min(try_cast(date_unregistration AS INT)) AS left_day
    FROM studentRegistration GROUP BY ALL
),
act AS (
    SELECT code_module AS course, code_presentation AS run, id_student AS student,
           sum(sum_click) AS clicks, count(DISTINCT date) AS active_days,
           count(DISTINCT id_site) AS pages, $day - max(date) AS days_quiet,
           coalesce(sum(sum_click) FILTER (date > $day - 14), 0) AS clicks_14,
           count(DISTINCT date) FILTER (date > $day - 14) AS active_days_14,
           coalesce(sum(sum_click) FILTER (date > $day - 28 AND date <= $day - 14), 0)
               AS clicks_prev_14
    FROM studentVle WHERE date <= $day GROUP BY ALL
),
task AS (
    SELECT code_module AS course, code_presentation AS run, id_assessment,
           try_cast(date AS INT) AS due_day
    FROM assessments
    WHERE assessment_type <> 'Exam' AND try_cast(date AS INT) <= $day
),
done AS (
    SELECT t.course, t.run, s.id_student AS student,
           count(*) AS handed_in,
           sum((s.date_submitted::INT > t.due_day)::INT) AS late,
           avg(try_cast(s.score AS DOUBLE))
               FILTER (s.date_submitted::INT <= $day - $marking) AS mark
    FROM task t JOIN studentAssessment s USING (id_assessment)
    WHERE s.date_submitted::INT <= $day GROUP BY ALL
),
due AS (SELECT course, run, count(*) AS due FROM task GROUP BY ALL),
joined AS (
    SELECT i.*, r.registered_day,
           coalesce(clicks, 0) AS clicks, coalesce(active_days, 0) AS active_days,
           coalesce(pages, 0) AS pages, coalesce(days_quiet, $day + 30) AS days_quiet,
           coalesce(clicks_14, 0) AS clicks_14, coalesce(active_days_14, 0) AS active_days_14,
           coalesce(clicks_prev_14, 0) AS clicks_prev_14,
           coalesce(due, 0) AS due, coalesce(handed_in, 0) AS handed_in,
           greatest(coalesce(due, 0) - coalesce(handed_in, 0), 0) AS missed,
           coalesce(late, 0) AS late, mark
    FROM info i JOIN reg r USING (course, run, student)
    LEFT JOIN act USING (course, run, student)
    LEFT JOIN done USING (course, run, student)
    LEFT JOIN due USING (course, run)
    -- only people a tutor could still call that day
    WHERE (r.registered_day IS NULL OR r.registered_day <= $day)
      AND (r.left_day IS NULL OR r.left_day > $day)
)
-- Courses differ in how much clicking they need, so compare students within their own course.
SELECT *,
       percent_rank() OVER (PARTITION BY course, run ORDER BY clicks) AS clicks_rank,
       percent_rank() OVER (PARTITION BY course, run ORDER BY clicks_14) AS clicks_14_rank,
       CASE WHEN mark IS NOT NULL THEN
           percent_rank() OVER (PARTITION BY course, run, mark IS NULL ORDER BY mark) END AS mark_rank
FROM joined ORDER BY course, run, student
"""

WEEKS_SQL = """
SELECT code_module AS course, code_presentation AS run, id_student AS student,
       floor(date / 7)::INT AS week, sum(sum_click)::INT AS clicks
FROM studentVle WHERE date BETWEEN 0 AND $day AND code_presentation = $run GROUP BY ALL
"""


def connect(folder: Path) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute("SET memory_limit = '1500MB'")
    for name in ("studentInfo", "studentRegistration", "studentAssessment", "assessments"):
        con.execute(
            f"CREATE TABLE {name} AS FROM read_csv('{folder}/{name}.csv', all_varchar = true)"
        )
    for table, column in (
        ("studentInfo", "id_student"),
        ("studentRegistration", "id_student"),
        ("studentAssessment", "id_student"),
        ("studentAssessment", "id_assessment"),
        ("assessments", "id_assessment"),
    ):
        con.execute(f"ALTER TABLE {table} ALTER {column} TYPE BIGINT")
    con.execute(
        f"""CREATE TABLE studentVle AS SELECT code_module, code_presentation,
                id_student::INT AS id_student, id_site::INT AS id_site,
                date::SMALLINT AS date, sum_click::INT AS sum_click
            FROM read_csv('{folder}/studentVle.csv', all_varchar = true)"""
    )
    return con


def snapshot(con: duckdb.DuckDBPyConnection, day: int) -> pd.DataFrame:
    """One row per student still on the course on `day`."""
    return con.execute(SQL, {"day": day, "marking": MARKING_DAYS}).df()


def weekly_clicks(con: duckdb.DuckDBPyConnection, run: str, day: int) -> pd.DataFrame:
    return con.execute(WEEKS_SQL, {"day": day, "run": run}).df()
