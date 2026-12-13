"""Metamorphic, property-based and exhaustive-reference tests for the engine."""

import itertools
import sys
from pathlib import Path

import mongomock
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services.academic_policy import SchedulingPolicy  # noqa: E402
from app.services.resource_calendar import iter_sessions, parse_time_range  # noqa: E402
from app.services.scheduler import TimetableScheduler  # noqa: E402
from app.services.simulation import DatasetBuilder  # noqa: E402
from app.services.validation import validate_timetable  # noqa: E402

OK = ("OPTIMAL", "FEASIBLE")


def _run(db, days=("Monday", "Tuesday", "Wednesday", "Thursday", "Friday"), policy=None, **kw):
    return TimetableScheduler(
        db, list(days), 7, time_limit_seconds=15, num_search_workers=4, random_seed=3, policy=policy
    ).generate_schedule(**kw)


def _base(db, order=0, dept_name="CSE", fac_name="Shared Prof", extra_room=False):
    b = DatasetBuilder(db)
    batch = b.batch()
    d = b.department(dept_name)
    other = b.department("ECE")
    if extra_room:
        b.room("Unused Hall", 300)
    f = b.faculty(fac_name, None, max_hours=20, qualified=["MA"], allocation_mode="common")
    g = b.faculty("Core", d, max_hours=20, qualified=["C1"])
    classes = [b.klass("Y1", d, batch, "A"), b.klass("Y1", other, batch, "B")]
    if order:
        classes.reverse()
    for c in classes:
        b.subject(c, "Maths", "MA", 4, f)
    b.subject(classes[0], "Core", "C1", 3, g)
    return f


# ── Metamorphic relations ──────────────────────────────────────────────────
def test_reordering_records_preserves_feasibility():
    a, b = mongomock.MongoClient().a, mongomock.MongoClient().b
    _base(a, order=0)
    _base(b, order=1)
    assert (_run(a)["status"] in OK) == (_run(b)["status"] in OK)


def test_renaming_department_or_faculty_does_not_change_feasibility():
    a, b = mongomock.MongoClient().a, mongomock.MongoClient().b
    _base(a)
    fid = _base(b, dept_name="Computer Science & Engineering", fac_name="Dr. Renamed")
    ra, rb = _run(a), _run(b)
    assert ra["status"] in OK and rb["status"] in OK
    # Identity is the faculty id, not the display name.
    ids = {s.faculty_id for s in iter_sessions({"_id": "x", "schedule_data": rb["schedule"]}) if s.subject_code == "MA"}
    assert ids == {fid}


def test_adding_optional_resource_keeps_feasibility():
    db = mongomock.MongoClient().db
    _base(db, extra_room=False)
    assert _run(db)["status"] in OK
    db2 = mongomock.MongoClient().db2
    _base(db2, extra_room=True)
    assert _run(db2)["status"] in OK


def test_removing_unused_resource_keeps_existing_timetable_valid():
    db = mongomock.MongoClient().db
    _base(db)
    res = _run(db)
    unused = DatasetBuilder(db).faculty("Unused", None, qualified=["ZZ"])
    from bson import ObjectId

    db["faculty"].delete_one({"_id": ObjectId(unused)})
    assert validate_timetable(db, res["schedule"])["valid"]


def test_reducing_capacity_below_demand_fails_with_explanation():
    db = mongomock.MongoClient().db
    fid = _base(db)
    from bson import ObjectId

    db["faculty"].update_one({"_id": ObjectId(fid)}, {"$set": {"max_hours_per_week": 7}})
    res = _run(db)
    assert res["status"] == "INFEASIBLE"
    assert res["feasibility"]["status"] == "proven_infeasible"


def test_identical_faculty_names_keep_separate_identities():
    db = mongomock.MongoClient().db
    b = DatasetBuilder(db)
    batch, d = b.batch(), b.department("CSE")
    f1 = b.faculty("Dr. Rao", d, max_hours=5, qualified=["A"])
    f2 = b.faculty("Dr. Rao", d, max_hours=5, qualified=["B"])
    c = b.klass("C", d, batch)
    b.subject(c, "Alpha", "A", 5, f1)
    b.subject(c, "Beta", "B", 5, f2)
    res = _run(db)
    assert res["status"] in OK  # each Dr. Rao carries only their own 5 periods
    report = validate_timetable(db, res["schedule"])
    assert report["valid"] and report["warnings"] == 0


def test_duplicate_database_reference_does_not_duplicate_workload():
    db = mongomock.MongoClient().db
    b = DatasetBuilder(db)
    batch, d = b.batch(), b.department("CSE")
    f = b.faculty("F", d, max_hours=4, qualified=["A", "A"])
    c = b.klass("C", d, batch)
    b.subject(c, "Alpha", "A", 4, f)
    assert _run(db)["status"] in OK


# ── Property-based: whatever the solver returns must pass the validator ──
@settings(max_examples=12, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    n_classes=st.integers(1, 3),
    n_fac=st.integers(1, 3),
    hours=st.lists(st.integers(1, 4), min_size=3, max_size=3),
    unavailable=st.lists(st.tuples(st.sampled_from(["Monday", "Tuesday", "Wednesday"]), st.integers(1, 6)), max_size=4),
    combined=st.booleans(),
)
def test_property_solver_output_always_passes_independent_validation(n_classes, n_fac, hours, unavailable, combined):
    db = mongomock.MongoClient().prop
    b = DatasetBuilder(db, seed=n_classes * 10 + n_fac)
    batch, d = b.batch(), b.department("D")
    b.room("Hall", 200)
    facs = [
        b.faculty(f"F{i}", None, max_hours=12, qualified=["S0", "S1", "S2"], allocation_mode="common",
                  unavailable_slots=[{"day": day, "period": p} for day, p in unavailable] if i == 0 else [])
        for i in range(n_fac)
    ]
    shared = []
    for ci in range(n_classes):
        c = b.klass("Y", d, batch, chr(65 + ci), students=50)
        for k in range(3):
            sid = b.subject(c, f"S{k}", f"S{k}", hours[k], facs[k % n_fac])
            if k == 0:
                shared.append(sid)
    if combined and len(shared) > 1:
        b.combined_group("G", shared)
    res = _run(db, days=("Monday", "Tuesday", "Wednesday"), policy=SchedulingPolicy(max_same_subject_per_day=4))
    if res["status"] in OK:
        report = validate_timetable(db, res["schedule"])
        assert report["valid"], report["violations"]
    else:
        assert res["status"] in ("INFEASIBLE", "ERROR", "UNKNOWN")
        assert res.get("message")


# ── Exhaustive reference on tiny instances ───────────────────────────────
def _brute_force_feasible(hours, periods, blocked):
    """Two classes share one faculty on ONE day with ``periods`` periods.

    Class i needs hours[i] periods; the faculty cannot teach in ``blocked``.
    Feasible iff some assignment of periods exists with no faculty overlap.
    """
    free = [p for p in range(periods) if p not in blocked]
    for a in itertools.combinations(free, hours[0]):
        rest = [p for p in free if p not in a]
        if len(rest) >= hours[1]:
            return True
    return False


@pytest.mark.parametrize(
    "hours,blocked",
    [((1, 1), ()), ((2, 2), (0,)), ((2, 2), (0, 1)), ((3, 1), ()), ((3, 2), ()), ((2, 1), (1, 2, 3)), ((1, 2), (2,))],
)
def test_exhaustive_reference_matches_solver(hours, blocked):
    periods = 4
    db = mongomock.MongoClient().ref
    b = DatasetBuilder(db)
    batch = b.batch("Short", "09:00", "13:00", 60, None)
    d = b.department("D")
    f = b.faculty("F", None, max_hours=20, qualified=["X"], allocation_mode="common",
                  unavailable_slots=[{"day": "Monday", "period": p + 1} for p in blocked])
    for i, h in enumerate(hours):
        c = b.klass("C", d, batch, chr(65 + i))
        b.subject(c, "X", "X", h, f)
    res = _run(db, days=("Monday",), policy=SchedulingPolicy(max_same_subject_per_day=4))
    expected = _brute_force_feasible(hours, periods, set(blocked))
    assert (res["status"] in OK) == expected, (hours, blocked, res.get("message"))
    if expected:
        assert validate_timetable(db, res["schedule"])["valid"]


@pytest.mark.parametrize(
    "text,expected",
    [("9:00 AM - 10:00 AM", (540, 600)), ("12:30 PM - 1:20 PM", (750, 800)), ("09:00 - 09:50", (540, 590)), ("bad", None)],
)
def test_time_range_parsing(text, expected):
    assert parse_time_range(text) == expected
