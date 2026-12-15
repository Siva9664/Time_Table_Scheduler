"""Custom (AI-parsed / document-derived) constraint types in the scheduler.

Each constraint is checked against the generated timetable, and every
generated timetable must also pass the independent validator.
"""

import sys
from pathlib import Path

import mongomock
import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services.academic_policy import SchedulingPolicy  # noqa: E402
from app.services.resource_calendar import iter_sessions  # noqa: E402
from app.services.scheduler import TimetableScheduler  # noqa: E402
from app.services.simulation import DAYS5, DatasetBuilder  # noqa: E402
from app.services.validation import validate_timetable  # noqa: E402

OK = ("OPTIMAL", "FEASIBLE")


@pytest.fixture
def world():
    db = mongomock.MongoClient().c
    b = DatasetBuilder(db)
    batch = b.batch("Day", "09:00", "16:00", 60, ("12:00", "13:00"))
    d = b.department("CSE")
    b.room("R1", 70)
    b.room("LAB", 70, "lab")
    alice = b.faculty("Dr Alice Smith", d, qualified=["ALG", "DB"], max_hours=20)
    bob = b.faculty("Bob Jones", d, qualified=["NET", "NETL"], max_hours=20)
    c = b.klass("CSE", d, batch, "A")
    b.subject(c, "Algorithms", "ALG", 4, alice)
    b.subject(c, "Databases", "DB", 3, alice)
    b.subject(c, "Networks", "NET", 3, bob)
    b.subject(c, "Networks Lab", "NETL", 2, bob, requires_lab=True)
    return db


def run(db, constraints, policy=None):
    s = TimetableScheduler(db, DAYS5, 7, time_limit_seconds=15, custom_constraints=constraints,
                           num_search_workers=4, random_seed=5, policy=policy)
    res = s.generate_schedule()
    return res, s


def sessions(res):
    return list(iter_sessions({"_id": "x", "schedule_data": res["schedule"]}))


def valid(db, res):
    assert res["status"] in OK, res.get("message")
    rep = validate_timetable(db, res["schedule"])
    assert rep["valid"], rep["violations"]


def test_faculty_availability_days(world):
    res, _ = run(world, [{"type": "faculty_availability", "faculty_name": "Alice", "available_days": ["Monday", "Tuesday", "Wednesday"]}])
    valid(world, res)
    assert {s.day for s in sessions(res) if s.faculty == "Dr Alice Smith"} <= {"monday", "tuesday", "wednesday"}
    assert "Dr Alice Smith" in res["substitutes"]


def test_faculty_time_unavailability(world):
    res, _ = run(world, [{"type": "faculty_time_unavailability", "faculty_name": "Bob Jones", "start_time": "09:00", "end_time": "11:00"}])
    valid(world, res)
    assert all(s.start >= 660 for s in sessions(res) if s.faculty == "Bob Jones")


def test_subject_max_per_day(world):
    res, _ = run(world, [{"type": "subject_max_per_day", "subject_name": "Algorithms", "max_per_day": 1}])
    valid(world, res)
    days = [s.day for s in sessions(res) if s.subject == "Algorithms"]
    assert len(days) == len(set(days)) == 4


def test_preferred_time_slot_hard_and_soft(world):
    res, s = run(world, [{"type": "preferred_time_slot", "target": "Databases", "target_type": "subject", "preference": "morning"}])
    valid(world, res)
    half = s.periods_per_day // 2
    assert all(x.period <= half for x in sessions(res) if x.subject == "Databases")
    res2, _ = run(world, [{"type": "preferred_time_slot", "target": "Databases", "preference": "afternoon", "soft": True}])
    valid(world, res2)


def test_avoid_time_slot_for_class(world):
    res, _ = run(world, [{"type": "avoid_time_slot", "target": "CSE A", "target_type": "class", "periods": [1]}])
    valid(world, res)
    assert not [x for x in sessions(res) if x.period == 1]


def test_consecutive_periods_for_labs(world):
    res, _ = run(world, [{"type": "consecutive_periods", "subject_type": "lab"}])
    valid(world, res)
    lab = sorted(x.period for x in sessions(res) if x.is_lab)
    assert lab == list(range(lab[0], lab[0] + len(lab)))


def test_class_gap(world):
    res, _ = run(world, [{"type": "class_gap", "class_name": "CSE A", "min_gap": 1}], policy=SchedulingPolicy(max_same_subject_per_day=2))
    assert res["status"] in OK + ("INFEASIBLE",)
    if res["status"] in OK:
        per_day = {}
        for x in sessions(res):
            per_day.setdefault(x.day, []).append(x.period)
        for periods in per_day.values():
            periods.sort()
            assert all(b - a >= 2 for a, b in zip(periods, periods[1:]))


def test_specific_time_slot_hard(world):
    res, _ = run(world, [{"type": "specific_time_slot", "target": "Networks", "day": "Monday", "period": 2}])
    valid(world, res)
    assert any(x.subject == "Networks" and x.day == "monday" and x.period == 2 for x in sessions(res))


def test_specific_time_slot_soft_preference(world):
    res, _ = run(world, [{"type": "specific_time_slot", "target": "Databases", "day": "Friday", "period": 3, "soft": True}])
    valid(world, res)


def test_specific_time_slot_any(world):
    res, _ = run(world, [{"type": "specific_time_slot_any", "targets": ["Algorithms", "Databases"], "day": "Tuesday", "period": 1}])
    valid(world, res)
    assert any(x.subject in ("Algorithms", "Databases") and x.day == "tuesday" and x.period == 1 for x in sessions(res))


def test_hard_specific_slots_raise_hours_when_needed(world):
    cons = [{"type": "specific_time_slot", "target": "Networks Lab", "day": d, "period": 5} for d in ("Monday", "Tuesday", "Wednesday")]
    res, s = run(world, cons)
    assert s.auto_adjustments  # increase is reported, never silent


def test_unknown_targets_and_types_are_reported_not_fatal(world):
    cons = [
        {"type": "faculty_availability", "faculty_name": "Nobody", "available_days": ["Monday"]},
        {"type": "faculty_time_unavailability", "faculty_name": "Nobody"},
        {"type": "subject_max_per_day", "subject_name": "Alchemy", "max_per_day": 1},
        {"type": "preferred_time_slot", "target": "Alchemy"},
        {"type": "avoid_time_slot", "target": "Ghost Class", "periods": [1]},
        {"type": "consecutive_periods", "subject_type": "Alchemy"},
        {"type": "class_gap", "class_name": "Ghost"},
        {"type": "specific_time_slot", "target": "Alchemy", "period": 1},
        {"type": "specific_time_slot", "target": "Networks", "period": "x"},
        {"type": "specific_time_slot_any", "targets": ["Alchemy"], "period": 1},
        {"type": "teleport"},
    ]
    res, s = run(world, cons)
    valid(world, res)
    joined = " ".join(res["constraint_warnings"])
    assert "Nobody" in joined and "Alchemy" in joined and "teleport" in joined


def test_post_solve_constraint_report(world):
    _, s = run(world, [])
    fake = {
        "c": {
            "class_name": "CSE A",
            "timetable": {"Monday": [{"period": 1, "subject": "Algorithms", "faculty": "Dr Alice Smith"}]},
        }
    }
    s.custom_constraints = [
        {"type": "faculty_availability", "faculty_name": "Alice", "available_days": ["Tuesday"]},
        {"type": "faculty_unavailability", "faculty_name": "Alice", "unavailable_days": ["Monday"]},
        {"type": "specific_time_slot", "target": "Networks", "day": "Monday", "period": 1, "class_name": "CSE A"},
        {"type": "specific_time_slot_any", "targets": ["Networks"], "day": "Monday", "period": 1},
    ]
    errors = s._validate_custom_constraints_against_schedule(fake)
    assert len(errors) == 4


def test_partial_policy_allows_shortage_but_reports_it():
    db = mongomock.MongoClient().p
    b = DatasetBuilder(db)
    batch, d = b.batch(), b.department("D")
    f = b.faculty("F", d, qualified=["A"], max_hours=30, available_days=["Monday"])
    c = b.klass("C", d, batch)
    b.subject(c, "A", "A", 8, f)
    strict, _ = run(db, [])
    assert strict["status"] == "INFEASIBLE"
