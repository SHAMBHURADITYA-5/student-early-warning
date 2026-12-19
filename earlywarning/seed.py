"""Fill the database.

    python -m earlywarning.seed --demo                        # made-up students
    python -m earlywarning.seed --scores data/scores.parquet  # the Open University data

Prints a random password for each login. They're stored only as hashes, so note them down.
"""

from __future__ import annotations

import argparse
import secrets
from contextlib import closing
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from . import store


def demo_students(n: int = 240, seed: int = 4) -> pd.DataFrame:
    """Invented students in three invented courses."""
    rng = np.random.default_rng(seed)
    trouble = rng.beta(1.3, 3, n)
    due = 3
    missed = rng.binomial(due, trouble * 0.6)
    weeks = [
        np.maximum(0, rng.poisson(60 * (1 - t) * np.linspace(1, 1 - t, 8))).tolist() for t in trouble
    ]
    quiet = trouble > 0.75
    for w, q in zip(weeks, quiet, strict=True):
        if q:
            w[-2:] = [0, 0]
    df = pd.DataFrame(
        {
            "student": [f"S{1000 + i}" for i in range(n)],
            "course": rng.choice(["Statistics", "Python", "Databases"], n),
            "due": due, "missed": missed, "handed_in": due - missed,
            "late": rng.binomial(due - missed, 0.15),
            "mark": np.where(missed == due, np.nan, np.clip(85 - 60 * trouble + rng.normal(0, 8, n), 0, 100)),
            "past_attempts": rng.binomial(1, 0.1, n),
            "credits": rng.choice([60, 90, 120], n, p=[0.7, 0.2, 0.1]),
            "weeks": weeks,
            "clicks_14": [sum(w[-2:]) for w in weeks], "clicks_prev_14": [sum(w[-4:-2]) for w in weeks],
        }
    )
    df["active_days_14"] = np.minimum(14, np.ceil(df["clicks_14"] / 8)).astype(int)
    df["days_quiet"] = np.where(df["active_days_14"] == 0, rng.integers(14, 40, n), rng.integers(0, 6, n))
    df["clicks_14_rank"] = df.groupby("course")["clicks_14"].rank(pct=True)
    df["risk"] = np.where(df["active_days_14"] == 0, np.nan, np.clip(trouble * 1.1, 0.02, 0.97))
    rank = df.groupby("course")["risk"].rank(ascending=False)
    df["flagged"] = rank <= 0.1 * df.groupby("course")["risk"].transform("count")
    return df


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--demo", action="store_true")
    src.add_argument("--scores", type=Path)
    ap.add_argument("--db", type=Path, default=Path("earlywarning.db"))
    ap.add_argument(
        "--as-of", type=date.fromisoformat, help="last day the data covers, as YYYY-MM-DD (default: today)"
    )
    a = ap.parse_args()

    df = demo_students() if a.demo else pd.read_parquet(a.scores)
    store.create(a.db)
    with closing(store.connect(a.db)) as con, con:
        print(store.load_students(con, df, a.as_of), "students loaded")
        names = sorted(df["course"].unique())
        for name, role, which in (("tutor", "tutor", names[:1]), ("admin", "admin", [])):
            if con.execute("SELECT 1 FROM users WHERE name = ?", (name,)).fetchone():
                print(f"{name}: already exists, password unchanged")
                continue
            password = secrets.token_urlsafe(9)
            store.add_user(con, name, password, role, which)
            print(f"{name}: {password}", f"(sees {', '.join(which)})" if which else "(sees everything)")


if __name__ == "__main__":
    main()
