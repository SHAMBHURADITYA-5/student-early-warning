"""Train on past courses, test on the next ones, and compare with the rule tutors already use.

    python -m earlywarning.model --data data
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from .features import AUDIT, FEATURES, KEY, connect, snapshot, weekly_clicks

DAYS = (30, 60, 90, 120)
APP_DAY = 60  # the day the app shows
BUDGET = 0.10  # tutors can call one student in ten
TRAIN, VALID, TEST = ["2013B", "2013J"], ["2014B"], ["2014J"]


def candidates() -> dict:
    return {
        "logistic": make_pipeline(
            SimpleImputer(strategy="median", add_indicator=True),
            StandardScaler(),
            LogisticRegression(max_iter=2000, C=0.1),
        ),
        "boosted trees": HistGradientBoostingClassifier(
            learning_rate=0.04, max_iter=200, max_leaf_nodes=12, min_samples_leaf=80,
            l2_regularization=5.0, random_state=0,
        ),
    }


def tutor_rule(df: pd.DataFrame) -> np.ndarray:
    """Most missed work first, then longest silence. No training needed."""
    return (df["missed"] * 1000 + df["days_quiet"]).to_numpy(float)


def pick(df: pd.DataFrame, score: np.ndarray, budget: float = BUDGET) -> np.ndarray:
    """Flag the top share of each course, so every tutor gets a fair list."""
    place = (
        pd.Series(score, index=df.index)
        .groupby([df["course"], df["run"]])
        .rank(ascending=False, method="first")
    )
    size = df.groupby(["course", "run"])["lost"].transform("size")
    return (place <= np.ceil(size * budget)).to_numpy()


def measure(df: pd.DataFrame, flagged: np.ndarray) -> dict[str, float]:
    lost = df["lost"].to_numpy() == 1
    return {
        "right": float(lost[flagged].mean()),  # of those called, how many needed it
        "found": float(flagged[lost].mean()),  # of those who needed it, how many were called
    }


def right_gap_ci(df: pd.DataFrame, a: np.ndarray, b: np.ndarray, rounds: int = 1000) -> dict:
    """How much more often list `a` is right than list `b`, with a 95% interval."""
    lost = df["lost"].to_numpy()
    rng = np.random.default_rng(0)
    draws = []
    for _ in range(rounds):
        i = rng.integers(0, len(df), len(df))
        draws.append(lost[i][a[i]].mean() - lost[i][b[i]].mean())
    low, high = np.percentile(draws, [2.5, 97.5])
    return {"gap": float(lost[a].mean() - lost[b].mean()), "low": float(low), "high": float(high)}


def missed_by_group(df: pd.DataFrame, flagged: np.ndarray) -> dict:
    """Of the students who failed or left, what share did the list find in each group?"""
    out = {}
    for col in AUDIT:
        for value in sorted(df[col].dropna().unique(), key=str):
            m = ((df[col] == value) & (df["lost"] == 1)).fillna(False).to_numpy(bool)
            if m.any():
                out[f"{col}={value}"] = {"needed_help": int(m.sum()), "found": float(flagged[m].mean())}
    return out


def run_day(df: pd.DataFrame) -> tuple[dict, pd.DataFrame]:
    train, valid, test = (
        df[df["run"].isin(r)].reset_index(drop=True) for r in (TRAIN, VALID, TEST)
    )
    tried = {}
    for name, m in candidates().items():
        p = m.fit(train[FEATURES], train["lost"]).predict_proba(valid[FEATURES])[:, 1]
        tried[name] = measure(valid, pick(valid, p))["right"]
    best = max(tried, key=tried.get)

    # The choice is made, so the validation courses can join the training data.
    past = pd.concat([train, valid])
    model = candidates()[best].fit(past[FEATURES], past["lost"])
    risk = model.predict_proba(test[FEATURES])[:, 1]
    ours, rule = pick(test, risk), pick(test, tutor_rule(test))
    result = {
        "students": len(test),
        "lost_later": float(test["lost"].mean()),
        "tried_on_validation": tried,
        "chosen": best,
        "auc": float(roc_auc_score(test["lost"], risk)),
        "rule_auc": float(roc_auc_score(test["lost"], tutor_rule(test))),
        "calls": int(ours.sum()),
        "model": measure(test, ours),
        "rule": measure(test, rule),
        "gap": right_gap_ci(test, ours, rule),
        "groups": missed_by_group(test, ours),
        "groups_rule": missed_by_group(test, rule),
    }
    return result, test.assign(risk=risk, flagged=ours)


def chart(results: dict, out: Path) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plt.rcParams.update({"font.size": 11, "axes.spines.top": False, "axes.spines.right": False})
    fig, ax = plt.subplots(figsize=(7.5, 4))
    x = np.arange(len(results))
    series = [
        ("Calling at random", "#8a8f98", lambda r: r["lost_later"]),
        ("Tutor's rule", "#c8611a", lambda r: r["rule"]["right"]),
        ("Model", "#2563a8", lambda r: r["model"]["right"]),
    ]
    for i, (label, color, get) in enumerate(series):
        vals = [100 * get(r["active"]) for r in results.values()]
        b = ax.bar(x + (i - 1) * 0.27, vals, 0.25, color=color, label=label)
        ax.bar_label(b, fmt="%.0f%%", padding=2, fontsize=10)
    ax.set_xticks(x, [f"Day {d}" for d in results])
    ax.set(ylim=(0, 100), ylabel="Calls that reach a student in trouble (%)")
    ax.set_title("Calling one in ten students who are still active", loc="left", fontsize=12)
    ax.legend(frameon=False, ncol=3, loc="upper left")
    fig.savefig(out / "calls.png", dpi=160, bbox_inches="tight")


def with_weeks(scored: pd.DataFrame, weeks: pd.DataFrame, n: int) -> pd.DataFrame:
    """Add each student's clicks per week as a list, for the chart in the app."""
    wide = weeks.pivot_table(index=KEY, columns="week", values="clicks", fill_value=0)
    wide = wide.reindex(columns=range(n), fill_value=0).astype(int)
    lists = {k: v for k, v in zip(wide.index, wide.to_numpy().tolist(), strict=True)}
    keys = scored[KEY].itertuples(index=False, name=None)
    return scored.assign(weeks=[lists.get(k, [0] * n) for k in keys])


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data", type=Path, required=True, help="folder with the OULAD CSV files")
    ap.add_argument("--reports", type=Path, default=Path("reports"))
    ap.add_argument("--scores", type=Path, default=Path("data/scores.parquet"))
    a = ap.parse_args()
    a.reports.mkdir(exist_ok=True)
    a.scores.parent.mkdir(parents=True, exist_ok=True)
    con = connect(a.data)
    results = {}
    for day in DAYS:
        df = snapshot(con, day)
        here = df["active_days_14"] > 0
        now = df["run"].isin(TEST)
        everyone, _ = run_day(df)
        active, scored = run_day(df[here])
        lost = now & (df["lost"] == 1)
        results[day] = {
            "everyone": everyone,
            "active": active,
            "quiet_share": float((~here)[now].mean()),
            "lost_if_quiet": float(df.loc[now & ~here, "lost"].mean()),
            "lost_still_active": float(here[lost].mean()),
        }
        if day == APP_DAY:
            quiet = df[now & ~here].assign(risk=np.nan, flagged=False)
            both = pd.concat([scored, quiet], ignore_index=True)
            both = with_weeks(both, weekly_clicks(con, TEST[0], day), day // 7)
            both.drop(columns=["lost", *AUDIT]).to_parquet(a.scores)
    (a.reports / "metrics.json").write_text(json.dumps(results, indent=2))
    chart(results, a.reports)
    for day, r in results.items():
        m = r["active"]
        print(day, m["chosen"], m["model"], m["rule"], m["gap"])


if __name__ == "__main__":
    main()
