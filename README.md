# Student early warning

[![tests](https://github.com/SHAMBHURADITYA-5/student-early-warning/actions/workflows/tests.yml/badge.svg)](https://github.com/SHAMBHURADITYA-5/student-early-warning/actions/workflows/tests.yml)

A web app that tells college tutors which students to call this week, and why.

![The list of students to call](reports/list.png)

Each student has a page with their recent activity and a form to record the call.

![A student's page](reports/student.png)

## Where the model helps, and where it doesn't

I tested it on 32,593 enrolments at the UK's Open University. It learned from the 2013 and early 2014 courses, and I scored it on the late 2014 ones.

At first I ranked everyone. **The model was no better than a rule any tutor could apply:** call whoever missed the most work, then whoever has been silent longest. At day 60 the rule's calls were right 92% of the time, and the model's 90%.

But most of those students had already stopped logging in. Of the ones silent for two weeks, 78% failed or left. You don't need a model to find them, and by then a call may be too late.

So I asked about the others. At day 60, 70% of the students who'd go on to fail or leave **were still logging in**. That's where the model earns its place:

![Share of calls that reach a student in trouble](reports/calls.png)

| Day of the course | At random | Tutor's rule | Model | Model's lead (95% interval) |
| ---: | ---: | ---: | ---: | ---: |
| 30 | 38% | 66% | **72%** | 6 points (3 to 9) |
| 60 | 31% | 61% | **68%** | 7 points (4 to 11) |
| 90 | 25% | 50% | **65%** | 16 points (11 to 20) |
| 120 | 24% | 54% | **67%** | 12 points (8 to 16) |

That's why the app has two lists. "Gone quiet" uses the plain rule. "Still here, struggling" uses the model.

## Is it fair?

The model never sees gender, disability, age or postcode. I checked afterwards which struggling students it found at day 60, with one call for every ten students:

| Struggling students | Found by the model | Found by the rule |
| --- | ---: | ---: |
| Women | 19% | 20% |
| Men | 24% | 20% |
| Disabled | 29% | 24% |
| Not disabled | 21% | 19% |
| From poorer areas | 23% | 20% |
| From other areas | 21% | 20% |

It finds men more often than women, and the rule doesn't. I don't know why yet. A college should settle that before using it.

## Built for student records

- Tutors see only their own courses. Asking for anyone else's student gives "not found".
- Every record opened, call saved and list downloaded goes in a log that only admins can read.
- Passwords are stored as salted scrypt hashes. Five wrong tries lock the name for ten minutes.
- Forms carry a secret token, so another website can't submit one for you.
- Downloaded spreadsheets can't run a formula hidden in the data.

The [tests](tests/test_app.py) check each of these.

## What it can't tell you

- It finds students who look likely to fail. It can't say whether a call would help. Only a trial could.
- The reasons shown are what stands out about a student. They aren't proof of a cause.
- This is one distance-learning university in 2013 and 2014. Another college would need to retrain it.
- Day 90 falls around the Christmas break, so more students look quiet than really are. The numbers above don't correct for that.

## Term breaks

An admin can enter the college's break dates under "Term breaks". Those days don't count as silence, so a student who was active up to the break isn't on "Gone quiet" the first day back.

This changes only that list. The model still sees the plain 14 days, and a student taken off the list isn't scored until the next data load. If the data isn't from today, say which day it covers with `--as-of YYYY-MM-DD` when loading it.

## Try it

```bash
pip install -e ".[dev]"
python -m earlywarning.seed --demo
uvicorn --factory earlywarning.app:create_app
```

The second command makes up 240 students and prints two logins. Then open http://127.0.0.1:8000.

To rerun the study, unzip the [Open University data](https://archive.ics.uci.edu/dataset/349/open+university+learning+analytics+dataset) into `data/`:

```bash
python -m earlywarning.model --data data
```

| File | What it does |
| --- | --- |
| [features.py](earlywarning/features.py) | What was known about each student on a given day |
| [model.py](earlywarning/model.py) | Training, testing and the fairness check |
| [app.py](earlywarning/app.py), [store.py](earlywarning/store.py) | The web app and its database |
| [metrics.json](reports/metrics.json) | Every number on this page |

Data: Kuzilek, Hlosta and Zdrahal, *Open University Learning Analytics dataset*, 2017, CC BY 4.0.
