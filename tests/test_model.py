import csv

import numpy as np
import pandas as pd
import pytest

from earlywarning.features import AUDIT, FEATURES, connect, snapshot, weekly_clicks
from earlywarning.model import measure, pick, run_day, tutor_rule, with_weeks
from earlywarning.reasons import reasons

M = ["A", "2014J"]


def write(path, header, rows):
    with path.open("w", newline="") as f:
        w = csv.writer(f, quoting=csv.QUOTE_ALL)
        w.writerow(header)
        w.writerows(rows)


@pytest.fixture
def con(tmp_path):
    course = ["code_module", "code_presentation"]
    info = [
        [*M, s, "F", "x", "y", "0-10%", "z", "0", "60", "N", r]
        for s, r in [(1, "Pass"), (2, "Fail"), (3, "Withdrawn"), (4, "Withdrawn"), (5, "Pass")]
    ]
    write(
        tmp_path / "studentInfo.csv",
        [*course, "id_student", "gender", "region", "highest_education", "imd_band", "age_band",
         "num_of_prev_attempts", "studied_credits", "disability", "final_result"],
        info,
    )
    write(
        tmp_path / "studentRegistration.csv",
        [*course, "id_student", "date_registration", "date_unregistration"],
        [[*M, 1, -20, "?"], [*M, 2, -20, "?"], [*M, 3, -20, 80], [*M, 4, -20, 30], [*M, 5, 70, "?"]],
    )
    write(
        tmp_path / "assessments.csv",
        [*course, "id_assessment", "assessment_type", "date", "weight"],
        [[*M, 11, "TMA", 20, 10], [*M, 12, "TMA", 50, 10], [*M, 13, "TMA", 70, 10],
         [*M, 14, "Exam", 40, 100]],
    )
    write(
        tmp_path / "studentAssessment.csv",
        ["id_assessment", "id_student", "date_submitted", "is_banked", "score"],
        [[11, 1, 18, 0, 80], [12, 1, 55, 0, 10], [13, 1, 58, 0, 90], [11, 2, 25, 0, "?"], [12, 2, 65, 0, 99]],
    )
    write(
        tmp_path / "studentVle.csv",
        [*course, "id_student", "id_site", "date", "sum_click"],
        [[*M, 1, 7, 10, 5], [*M, 1, 8, 59, 3], [*M, 1, 7, 61, 1000], [*M, 2, 7, 40, 4]],
    )
    return connect(tmp_path)


def test_only_students_who_can_still_be_called(con):
    # 4 left on day 30 and 5 hasn't joined yet. 3 leaves later, which nobody knows on day 60.
    assert list(snapshot(con, 60)["student"]) == [1, 2, 3]


def test_nothing_after_the_day_is_used(con):
    s = snapshot(con, 60).set_index("student")
    assert s.loc[1, "clicks"] == 8  # not the 1000 clicks on day 61
    assert (s.loc[1, "days_quiet"], s.loc[1, "clicks_14"]) == (1, 3)
    assert s["due"].tolist() == [2, 2, 2]  # the day 70 task and the exam don't count
    assert s.loc[2, "handed_in"] == 1  # the day 65 hand-in doesn't count


def test_marks_count_only_once_they_could_have_been_marked(con):
    s = snapshot(con, 60).set_index("student")
    assert s.loc[1, "mark"] == 80  # handed in on day 55, so not marked by day 60
    assert np.isnan(s.loc[2, "mark"])


def test_missed_and_late_work(con):
    s = snapshot(con, 60).set_index("student")
    assert s["missed"].to_dict() == {1: 0, 2: 1, 3: 2}
    assert s["late"].to_dict() == {1: 1, 2: 1, 3: 0}


def test_personal_details_never_reach_the_model():
    assert not set(FEATURES) & {*AUDIT, "region", "age_band", "imd_band", "student", "lost"}


def test_weeks_fill_gaps_with_zero(con):
    scored = with_weeks(snapshot(con, 60), weekly_clicks(con, "2014J", 60), 8)
    assert scored["weeks"].tolist() == [[0, 5, 0, 0, 0, 0, 0, 0], [0, 0, 0, 0, 0, 4, 0, 0], [0] * 8]


def test_each_course_gets_its_share_of_calls():
    df = pd.DataFrame({"course": ["A"] * 20 + ["B"] * 40, "run": "r", "lost": 0})
    flagged = pick(df, np.arange(60.0))
    assert flagged[:20].sum() == 2 and flagged[20:].sum() == 4


def test_tutor_rule_puts_missed_work_before_silence():
    df = pd.DataFrame({"missed": [0, 1, 1], "days_quiet": [90, 1, 5]})
    assert list(np.argsort(-tutor_rule(df))) == [2, 1, 0]


def test_measure():
    df = pd.DataFrame({"lost": [1, 1, 0, 0]})
    m = measure(df, np.array([True, False, True, False]))
    assert m == {"right": 0.5, "found": 0.5}


def test_whole_run_learns_from_past_courses_only():
    rng = np.random.default_rng(0)
    n = 1200
    df = pd.DataFrame({f: rng.normal(size=n) for f in FEATURES})
    df["missed"], df["days_quiet"] = rng.integers(0, 3, n), rng.integers(0, 14, n)
    df["lost"] = (rng.normal(size=n) < -df["mark"]).astype(int)
    df["course"], df["student"] = "A", range(n)
    df["run"] = np.repeat(["2013B", "2013J", "2014B", "2014J"], n // 4)
    df["gender"], df["disability"], df["deprived"] = "F", "N", False
    result, scored = run_day(df)
    assert set(scored["run"]) == {"2014J"}
    assert result["model"]["right"] > result["rule"]["right"]
    assert result["calls"] == 30


def test_reasons_read_like_a_person_wrote_them():
    s = {
        "active_days_14": 2, "missed": 1, "due": 3, "mark": 42.0, "clicks_prev_14": 100,
        "clicks_14": 30, "clicks_14_rank": 0.1, "late": 1, "past_attempts": 0, "credits": 60,
    }
    assert reasons(s, 71.0) == [
        "Missed 1 of 3 assignments",
        "Average mark 42, when the middle of the class has 71",
        "Activity down 70% in two weeks",
        "1 late assignment",
    ]
    calm = {**s, "missed": 0, "mark": float("nan"), "clicks_14": 95, "clicks_14_rank": 0.8, "late": 0}
    assert reasons(calm, 71.0) == ["Several small signs, none large on its own"]
