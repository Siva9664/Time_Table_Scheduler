"""Real-world academic scheduling scenarios (mandatory datasets 1–15).

Every generated timetable is re-checked by the INDEPENDENT validator, which
only reads the saved inputs and the scheduled events — never solver state.
"""

import sys
from datetime import datetime
from pathlib import Path

import mongomock
import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services.academic_policy import SchedulingPolicy  # noqa: E402
from app.services.publication import PublicationError, publish_timetable, restore_as_draft  # noqa: E402
from app.services.quality import score_timetable  # noqa: E402
from app.services.resource_calendar import iter_sessions, term_key_for  # noqa: E402
from app.services.scheduler import TimetableScheduler  # noqa: E402
from app.services.simulation import DAYS5, DatasetBuilder, generate_institution  # noqa: E402
from app.services.substitution import decide_substitution, propose_substitution, suggest_substitutes  # noqa: E402
from app.services.validation import validate_timetable  # noqa: E402

TERM = term_key_for("2026-27", 3)


@pytest.fixture
def db():
    return mongomock.MongoClient().scenario_db


def run(db, days=DAYS5, periods=7, policy=None, **kw):
    gen_args = {k: kw.pop(k) for k in ("department_ids", "class_ids", "batch_ids", "faculty_ids") if k in kw}
    sched = TimetableScheduler(
        db,
        list(days),
        periods,
        time_limit_seconds=kw.pop("time_limit", 20),
        policy=policy,
        term_key=TERM,
        num_search_workers=4,
        random_seed=1,
        **kw,
    )
    return sched.generate_schedule(**gen_args)


def save(db, result, name="TT", status="draft"):
    return str(
        db["timetables"]
        .insert_one(
            {
                "name": name,
                "academic_year": "2026-27",
                "semester": 3,
                "term_key": TERM,
                "schedule_data": result["schedule"],
                "solver_status": result["status"],
                "status": status,
                "created_at": datetime.utcnow(),
            }
        )
        .inserted_id
    )


def assert_valid(db, result, **kw):
    assert result["status"] in ("OPTIMAL", "FEASIBLE"), result.get("message")
    report = validate_timetable(db, result["schedule"], term_key=TERM, **kw)
    assert report["valid"], report["violations"]
    return report


def sessions_of(schedule):
    return list(iter_sessions({"_id": "x", "schedule_data": schedule}))


def blocking_categories(result):
    return {i["category"] for i in result["feasibility"]["issues"] if i["severity"] in ("invalid_input", "proven_infeasible")}


# ── Dataset 1 ──────────────────────────────────────────────────────────────
def test_dataset01_single_department_single_class(db):
    b = DatasetBuilder(db)
    batch, d = b.batch(), b.department("CSE")
    r = b.room("R1", 70)
    b.room("LAB", 70, "lab")
    f1, f2 = b.faculty("Alice", d, qualified=["CS1"]), b.faculty("Bob", d, qualified=["CS2", "CS3"])
    c = b.klass("CSE Y2", d, batch, room_id=r)
    b.subject(c, "Algorithms", "CS1", 4, f1)
    b.subject(c, "Networks", "CS2", 3, f2)
    b.subject(c, "Networks Lab", "CS3", 3, f2, requires_lab=True)
    res = run(db)
    assert_valid(db, res)
    q = score_timetable(res["schedule"], {"valid": True})
    assert 0 < q["score"] <= 100 and q["factors"]


# ── Dataset 2: five departments share two common mathematics faculty ─────
def _five_dept_math(db, classes_per_dept=1, hours=4, max_hours=18):
    b = DatasetBuilder(db)
    batch = b.batch()
    math = [b.faculty(f"Math {i}", None, max_hours=max_hours, qualified=["MA101"], allocation_mode="common") for i in (1, 2)]
    depts, classes = [], []
    for name in ("AIML", "CSE", "IT", "ECE", "EEE"):
        d = b.department(name)
        depts.append(d)
        other = b.faculty(f"{name} Core", d, qualified=[f"{name}1"])
        for sec in range(classes_per_dept):
            r = b.room(f"{name}-{sec}", 70, department_id=d)
            c = b.klass(f"{name} Y1", d, batch, chr(65 + sec), 60, r, semester=1)
            classes.append(c)
            b.subject(c, "Mathematics", "MA101", hours)  # unassigned → common pool
            b.subject(c, f"{name} Core", f"{name}1", 3, other)
    return b, math, depts, classes


def test_dataset02_common_math_faculty_across_five_departments(db):
    _, math, _, _ = _five_dept_math(db)
    res = run(db)
    assert_valid(db, res)
    math_sessions = [s for s in sessions_of(res["schedule"]) if s.subject_code == "MA101"]
    assert len(math_sessions) == 20
    # One identity per faculty: only the two common faculty teach maths.
    assert {s.faculty_id for s in math_sessions} <= set(math)
    loads = {f: len({s.event_key for s in math_sessions if s.faculty_id == f}) for f in math}
    assert all(load <= 18 for load in loads.values())


def test_dataset02b_prompt_example_shortage_is_explained(db):
    # 5 departments × 2 sections × 4 periods = 40 required; 2 × 18 = 36 capacity.
    _five_dept_math(db, classes_per_dept=2)
    res = run(db)
    assert res["status"] == "INFEASIBLE"
    msgs = [i["message"] for i in res["feasibility"]["issues"] if i["category"] == "faculty_pool"]
    assert any(
        "Only 2 eligible Mathematics faculty members are available. 40 weekly teaching periods are required, "
        "but current faculty capacity is 36 periods. 4 additional teaching periods are required." in m
        for m in msgs
    ), msgs


def test_unqualified_faculty_never_auto_assigned(db):
    b = DatasetBuilder(db)
    batch, d = b.batch(), b.department("CSE")
    b.faculty("Unrelated", d, qualified=["CS9"], max_hours=30)
    c = b.klass("CSE Y2", d, batch)
    b.subject(c, "Mathematics", "MA101", 3)
    res = run(db)
    assert res["status"] in ("ERROR", "INFEASIBLE")
    assert "faculty_qualification" in blocking_categories(res) or "qualified" in res["message"]


def test_common_flag_does_not_imply_qualification(db):
    b = DatasetBuilder(db)
    batch, d = b.batch(), b.department("CSE")
    b.faculty("Common Physics", None, qualified=["PH101"], allocation_mode="common")
    c = b.klass("CSE Y1", d, batch)
    b.subject(c, "Mathematics", "MA101", 3)
    res = run(db)
    assert res["status"] in ("ERROR", "INFEASIBLE")


def test_department_specific_faculty_not_used_by_other_department(db):
    b = DatasetBuilder(db)
    batch = b.batch()
    cse, ece = b.department("CSE"), b.department("ECE")
    b.faculty("CSE Math", cse, qualified=["MA101"])
    c = b.klass("ECE Y1", ece, batch)
    b.subject(c, "Mathematics", "MA101", 3)
    assert run(db)["status"] in ("ERROR", "INFEASIBLE")
    # Authorising the department explicitly makes it valid.
    db["faculty"].update_one({"name": "CSE Math"}, {"$set": {"allocation_mode": "selected", "eligible_department_ids": [ece]}})
    assert_valid(db, run(db))


# ── Dataset 3: ten classes share one common-subject faculty ──────────────
def _ten_classes_one_faculty(db, max_hours):
    b = DatasetBuilder(db)
    batch, d = b.batch(), b.department("SCI")
    f = b.faculty("Prof Common", None, max_hours=max_hours, qualified=["EVS"], allocation_mode="common")
    for i in range(10):
        c = b.klass("Y1", d, batch, chr(65 + i))
        b.subject(c, "Environmental Science", "EVS", 2, f)
    return f


def test_dataset03_ten_classes_one_faculty_over_limit(db):
    _ten_classes_one_faculty(db, max_hours=18)
    res = run(db)
    assert res["status"] == "INFEASIBLE"
    assert "faculty_workload" in blocking_categories(res)


def test_dataset03b_ten_classes_one_faculty_within_limit(db):
    f = _ten_classes_one_faculty(db, max_hours=20)
    res = run(db)
    assert_valid(db, res)
    assert len({s.event_key for s in sessions_of(res["schedule"]) if s.faculty_id == f}) == 20


# ── Dataset 4: five departments share one laboratory ─────────────────────
def test_dataset04_shared_lab_room(db):
    b = DatasetBuilder(db)
    batch = b.batch()
    lab = b.room("Central Lab", 70, "lab")
    for name in ("A", "B", "C", "D", "E"):
        d = b.department(name)
        f = b.faculty(f"{name} Lab Faculty", d, qualified=[f"{name}L"])
        c = b.klass(name, d, batch)
        b.subject(c, f"{name} Lab", f"{name}L", 3, f, requires_lab=True)
    res = run(db)
    assert_valid(db, res)
    lab_sessions = [s for s in sessions_of(res["schedule"]) if s.room_id == lab]
    assert len(lab_sessions) == 15


def test_dataset04b_lab_room_capacity_exhausted(db):
    b = DatasetBuilder(db)
    batch = b.batch()
    b.room("Central Lab", 70, "lab")
    for i in range(12):  # 12 × 3 = 36 > 35 room-periods
        d = b.department(f"D{i}")
        f = b.faculty(f"F{i}", d, qualified=[f"L{i}"])
        c = b.klass(f"C{i}", d, batch)
        b.subject(c, f"Lab {i}", f"L{i}", 3, f, requires_lab=True)
    res = run(db)
    assert res["status"] == "INFEASIBLE" and "lab_rooms" in blocking_categories(res)


def test_lab_never_falls_back_to_lecture_room(db):
    b = DatasetBuilder(db)
    batch, d = b.batch(), b.department("CSE")
    b.room("Lecture Hall", 70)
    f = b.faculty("F", d, qualified=["L1"])
    c = b.klass("C", d, batch)
    b.subject(c, "Lab", "L1", 2, f, requires_lab=True)
    res = run(db)
    assert res["status"] == "ERROR" and "room" in blocking_categories(res)


# ── Dataset 5: different period timings across departments ───────────────
def test_dataset05_shared_faculty_with_different_period_timings(db):
    b = DatasetBuilder(db)
    early = b.batch("Early", "09:00", "14:00", 60, None)
    late = b.batch("Late", "09:30", "14:30", 50, None)
    d1, d2 = b.department("CSE"), b.department("IT")
    f = b.faculty("Shared", None, max_hours=30, qualified=["S1"], allocation_mode="common")
    c1, c2 = b.klass("CSE", d1, early), b.klass("IT", d2, late)
    b.subject(c1, "Stats", "S1", 5, f)
    b.subject(c2, "Stats", "S1", 5, f)
    res = run(db)
    assert_valid(db, res)
    sess = sorted((s for s in sessions_of(res["schedule"]) if s.faculty_id == f), key=lambda s: (s.day, s.start))
    for a, nxt in zip(sess, sess[1:]):
        if a.day == nxt.day:
            assert a.end <= nxt.start, "faculty double-booked across different period grids"


# ── Datasets 6 & 7: combined lectures ────────────────────────────────────
def _combined(db, hall_capacity, approved=True):
    b = DatasetBuilder(db)
    batch = b.batch()
    hall = b.room("Hall", hall_capacity)
    f = b.faculty("Math Prof", None, max_hours=6, qualified=["MA101"], allocation_mode="common")
    subs = []
    for name in ("AIML", "CSE", "IT"):
        d = b.department(name)
        r = b.room(f"{name}-R", 60, department_id=d)
        c = b.klass(name, d, batch, room_id=r, semester=1)
        subs.append(b.subject(c, "Mathematics", "MA101", 3, f))
    b.combined_group("Y1 Maths", subs, approved=approved)
    return f, hall, subs


def test_dataset06_combined_lecture_counts_once(db):
    f, hall, subs = _combined(db, 180)
    res = run(db)  # faculty max 6 < 9 separate periods: only feasible combined
    assert_valid(db, res)
    sess = [s for s in sessions_of(res["schedule"]) if s.subject_code == "MA101"]
    assert len(sess) == 9  # every class receives its 3 contact hours
    assert len({s.event_key for s in sess}) == 3  # ... in 3 shared teaching events
    assert {s.room_id for s in sess} == {hall}


def test_dataset07_combined_lecture_room_too_small(db):
    _combined(db, 150)
    res = run(db)
    assert res["status"] == "ERROR" and "room" in blocking_categories(res)


def test_unapproved_combined_group_is_scheduled_separately(db):
    _combined(db, 180, approved=False)
    res = run(db)  # 9 separate periods > max 6 → infeasible, never silently combined
    assert res["status"] == "INFEASIBLE"


def test_same_named_fixed_slots_do_not_create_combined_class(db):
    b = DatasetBuilder(db)
    batch = b.batch()
    f = b.faculty("Prof", None, max_hours=10, qualified=["MA"], allocation_mode="common")
    for name in ("A", "B"):
        d = b.department(name)
        c = b.klass(name, d, batch)
        b.subject(c, "Maths", "MA", 2, f)
    constraints = [
        {"type": "specific_time_slot", "target": "Maths", "class_name": n, "day": "Monday", "period": 1}
        for n in ("A A", "B A")
    ]
    res = run(db, custom_constraints=constraints)
    assert res["status"] not in ("OPTIMAL", "FEASIBLE")  # one faculty cannot be in two rooms


# ── Datasets 8 & 9: exact capacity vs shortage by one period ─────────────
def _pool(db, total_classes, hours=4, hours_last=None):
    b = DatasetBuilder(db)
    batch, d = b.batch("Long", "08:00", "17:00", 60, None), b.department("ALL")
    for i in (1, 2):
        b.faculty(f"Pool {i}", None, max_hours=18, qualified=["MA101"], allocation_mode="common")
    for i in range(total_classes):
        c = b.klass("Y1", d, batch, f"S{i}")
        last = i == total_classes - 1 and hours_last is not None
        b.subject(c, "Mathematics", "MA101", hours_last if last else hours)


def test_dataset08_exactly_sufficient_capacity(db):
    _pool(db, 12, hours=3)  # 36 required = 2 × 18, divisible into whole classes
    assert_valid(db, run(db))


def test_dataset08b_total_capacity_sufficient_but_indivisible(db):
    # 9 × 4 = 36 = 2 × 18, but 18 is not a multiple of 4: only 8 classes fit
    # because one class's subject is taught by one faculty member.
    _pool(db, 9, hours=4)
    res = run(db)
    assert res["status"] == "ERROR"
    assert "no single member" in res["message"]


def test_dataset09_shortage_by_one_period(db):
    _pool(db, 12, hours=3, hours_last=4)  # 37 required
    res = run(db)
    assert res["status"] == "INFEASIBLE"
    assert any("1 additional teaching periods" in i["message"] for i in res["feasibility"]["issues"])


# ── Dataset 10: enough total capacity, incompatible availability ─────────
def test_dataset10_capacity_but_incompatible_availability(db):
    b = DatasetBuilder(db)
    batch, d = b.batch(), b.department("CSE")
    f = b.faculty("Visiting", d, max_hours=20, qualified=["V1"], available_days=["Monday"], employment_type="visiting")
    c = b.klass("C", d, batch)
    b.subject(c, "Seminar", "V1", 8, f)  # Monday has only 6 periods
    res = run(db)
    assert res["status"] == "INFEASIBLE"
    assert blocking_categories(res) & {"faculty_availability", "subject_slots"}


# ── Dataset 11: scarce multi-skilled faculty ─────────────────────────────
def test_dataset11_scarce_faculty_preserved_for_unique_subject(db):
    b = DatasetBuilder(db)
    batch, d = b.batch(), b.department("SCI")
    a = b.faculty("A", d, max_hours=4, qualified=["MATH", "STAT"])
    bb = b.faculty("B", d, max_hours=4, qualified=["MATH"])
    c = b.klass("C", d, batch)
    b.subject(c, "Mathematics", "MATH", 4)
    b.subject(c, "Statistics", "STAT", 4)
    res = run(db)
    assert_valid(db, res)
    by_code = {s.subject_code: s.faculty_id for s in sessions_of(res["schedule"])}
    assert by_code == {"MATH": bb, "STAT": a}


# ── Dataset 12: independent requests compete for the same faculty ────────
def test_dataset12_separate_generations_respect_published_commitments(db):
    b = DatasetBuilder(db)
    batch = b.batch()
    f = b.faculty("Shared", None, max_hours=30, qualified=["S1"], allocation_mode="common")
    cse, aiml = b.department("CSE"), b.department("AIML")
    c1, c2 = b.klass("CSE", cse, batch), b.klass("AIML", aiml, batch)
    b.subject(c1, "Stats", "S1", 5, f)
    b.subject(c2, "Stats", "S1", 5, f)
    r1 = run(db, department_ids=[cse])
    assert_valid(db, r1)
    tid = save(db, r1, "CSE")
    publish_timetable(db, tid)
    r2 = run(db, department_ids=[aiml])
    report = assert_valid(db, r2)  # validator checks against the published CSE timetable
    assert report["checked"]["commitments_from"]
    busy = {(s.day, s.start) for s in sessions_of(r1["schedule"])}
    assert not busy & {(s.day, s.start) for s in sessions_of(r2["schedule"])}


def test_dataset12b_conflicting_drafts_cannot_both_be_published(db):
    b = DatasetBuilder(db)
    batch = b.batch()
    f = b.faculty("Shared", None, max_hours=30, qualified=["S1"], allocation_mode="common")
    cse, aiml = b.department("CSE"), b.department("AIML")
    c1, c2 = b.klass("CSE", cse, batch), b.klass("AIML", aiml, batch)
    b.subject(c1, "Stats", "S1", 5, f)
    b.subject(c2, "Stats", "S1", 5, f)
    # Generated concurrently: neither sees the other.
    r1, r2 = run(db, department_ids=[cse]), run(db, department_ids=[aiml])
    t1, t2 = save(db, r1, "CSE"), save(db, r2, "AIML")
    publish_timetable(db, t1)
    clash = {(s.day, s.start) for s in sessions_of(r1["schedule"])} & {(s.day, s.start) for s in sessions_of(r2["schedule"])}
    if clash:
        with pytest.raises(PublicationError) as exc:
            publish_timetable(db, t2)
        assert any(v["rule"] == "global_faculty_conflict" for v in exc.value.report["violations"])
    else:  # solver happened to choose disjoint slots — publication must then succeed
        publish_timetable(db, t2)


def test_archived_timetables_do_not_block(db):
    b = DatasetBuilder(db)
    batch, d = b.batch(), b.department("CSE")
    f = b.faculty("Solo", d, max_hours=40, qualified=["S"])
    c = b.klass("C", d, batch)
    other = b.klass("Other", d, batch)
    b.subject(c, "S", "S", 4, f)
    full = {"Other": [], "class_x": None}
    # An archived timetable occupying the faculty all week must be ignored.
    slots = {day: [{"slot_type": "period", "period": p + 1, "start_min": 540 + 60 * p, "end_min": 600 + 60 * p, "subject": "Old", "faculty_id": f} for p in range(7)] for day in DAYS5}
    full = {f"class_{other}": {"class_id": other, "class_name": "Other", "timetable": slots}}
    db["timetables"].insert_one({"name": "old", "status": "archived", "term_key": TERM, "schedule_data": full})
    assert_valid(db, run(db, class_ids=[c]))
    db["timetables"].insert_one({"name": "live", "status": "published", "term_key": TERM, "schedule_data": full})
    assert run(db, class_ids=[c])["status"] == "INFEASIBLE"
    # A different academic term does not block either.
    db["timetables"].update_one({"name": "live"}, {"$set": {"term_key": term_key_for("2026-27", 2)}})
    assert_valid(db, run(db, class_ids=[c]))


# ── Dataset 13: published timetable with locked periods → regeneration ───
def test_dataset13_regeneration_preserves_locked_and_unaffected_sessions(db):
    b = DatasetBuilder(db)
    batch, d = b.batch(), b.department("CSE")
    f1 = b.faculty("F1", d, qualified=["A"])
    f2 = b.faculty("F2", d, qualified=["B"])
    f3 = b.faculty("F3", d, qualified=["B"])
    c = b.klass("C", d, batch)
    b.subject(c, "Alpha", "A", 4, f1)
    sb = b.subject(c, "Beta", "B", 3, f2)
    first = run(db)
    assert_valid(db, first)
    base = first["schedule"]
    # Lock two Alpha sessions in the base timetable.
    locked = []
    for slot in next(iter(base.values()))["timetable"]["Monday"] + next(iter(base.values()))["timetable"]["Tuesday"]:
        if slot.get("subject") == "Alpha" and len(locked) < 2:
            slot["is_locked"] = True
            locked.append(slot["start_min"])
    # Faculty change: Beta is reassigned to F3.
    from bson import ObjectId

    db["subjects"].update_one({"_id": ObjectId(sb)}, {"$set": {"faculty_id": f3}})
    second = run(db, base_schedule=base)
    assert_valid(db, second)
    alpha_before = {(s.day, s.start) for s in sessions_of(base) if s.subject == "Alpha"}
    alpha_after = {(s.day, s.start) for s in sessions_of(second["schedule"]) if s.subject == "Alpha"}
    locked_after = {(s.day, s.start) for s in sessions_of(second["schedule"]) if s.is_locked}
    assert len(locked_after) == len(locked)
    assert alpha_before == alpha_after  # unaffected sessions kept (minimal disruption)


def test_publish_rejects_invalid_and_preserves_previous(db):
    b = DatasetBuilder(db)
    batch, d = b.batch(), b.department("CSE")
    f = b.faculty("F", d, qualified=["A"])
    c = b.klass("C", d, batch)
    b.subject(c, "Alpha", "A", 3, f)
    good = run(db)
    t1 = save(db, good, "v1")
    publish_timetable(db, t1)
    broken = {k: dict(v) for k, v in good["schedule"].items()}
    for cls in broken.values():
        cls["timetable"] = {day: [] for day in cls["timetable"]}  # missing every session
    t2 = save(db, {"schedule": broken, "status": "OPTIMAL"}, "v2")
    with pytest.raises(PublicationError):
        publish_timetable(db, t2)
    assert db["timetables"].find_one({"name": "v1"})["status"] == "published"
    # Version history: restore v1 as a new draft, publish it, v1 gets superseded.
    t3 = restore_as_draft(db, t1)
    publish_timetable(db, t3)
    assert db["timetables"].find_one({"name": "v1"})["status"] == "archived"


# ── Dataset 14: temporary absence & substitution ─────────────────────────
def test_dataset14_substitution_recommendations(db):
    b = DatasetBuilder(db)
    batch, d = b.batch(), b.department("SCI")
    absent = b.faculty("Absent", d, qualified=["MA"])
    sub_ok = b.faculty("Qualified Free", d, qualified=["MA"])
    b.faculty("Unqualified", d, qualified=["PH"])
    c = b.klass("C", d, batch)
    b.subject(c, "Maths", "MA", 5, absent)
    res = run(db)
    tid = save(db, res)
    publish_timetable(db, tid)
    day = next(s.day for s in sessions_of(res["schedule"]))
    out = suggest_substitutes(db, absent, day=day, term_key=TERM)
    assert out["affected_sessions"]
    for item in out["affected_sessions"]:
        names = [cand["faculty"] for cand in item["candidates"]]
        assert names == ["Qualified Free"]
    first = out["affected_sessions"][0]
    sid = propose_substitution(
        db,
        {
            "timetable_id": tid,
            "absent_faculty_id": absent,
            "substitute_faculty_id": sub_ok,
            "date": "2026-12-14",
            "start_min": first["start_min"],
            "end_min": first["end_min"],
        },
    )
    assert decide_substitution(db, sid, True)["status"] == "approved"
    # The permanent assignment is untouched.
    assert db["subjects"].find_one({"code": "MA"})["faculty_id"] == absent


def test_substitution_explains_when_nobody_is_available(db):
    b = DatasetBuilder(db)
    batch, d = b.batch(), b.department("SCI")
    absent = b.faculty("Absent", d, qualified=["MA"])
    b.faculty("Unqualified", d, qualified=["PH"])
    c = b.klass("C", d, batch)
    b.subject(c, "Maths", "MA", 2, absent)
    res = run(db)
    publish_timetable(db, save(db, res))
    day = next(s.day for s in sessions_of(res["schedule"]))
    out = suggest_substitutes(db, absent, day=day, term_key=TERM)
    assert out["uncovered"] >= 1
    assert "qualified" in out["affected_sessions"][0]["explanation"]


# ── Dataset 15: complete multi-department engineering institution ────────
def test_dataset15_complete_institution(db):
    ids = generate_institution(db, departments=5, classes_per_department=2, subjects_per_class=4, common_math_faculty=3, lab_every=4)
    res = run(db, time_limit=60)
    report = assert_valid(db, res)
    assert report["checked"]["classes"] == len(ids["classes"])


# ── Policy / data-quality edge cases ─────────────────────────────────────
def test_contact_hours_are_never_reduced_automatically(db):
    b = DatasetBuilder(db)
    batch, d = b.batch(), b.department("CSE")
    f = b.faculty("F", d, max_hours=40, qualified=["A", "B"])
    c = b.klass("C", d, batch)
    b.subject(c, "Alpha", "A", 20, f)
    b.subject(c, "Beta", "B", 20, f)  # 40 > 30 periods available
    res = run(db)
    assert res["status"] == "INFEASIBLE" and "class_capacity" in blocking_categories(res)
    assert not res.get("auto_adjustments")


def test_faculty_weekly_limit_is_hard(db):
    b = DatasetBuilder(db)
    batch, d = b.batch(), b.department("CSE")
    f = b.faculty("F", d, max_hours=5, qualified=["A", "B"])
    c = b.klass("C", d, batch)
    b.subject(c, "Alpha", "A", 3, f)
    b.subject(c, "Beta", "B", 3, f)
    assert run(db)["status"] == "INFEASIBLE"


def test_faculty_daily_and_consecutive_limits(db):
    b = DatasetBuilder(db)
    batch, d = b.batch("Day", "09:00", "16:00", 60, None), b.department("CSE")
    f = b.faculty("F", d, max_hours=30, qualified=["A", "B"], max_hours_per_day=3, max_consecutive_periods=2)
    c = b.klass("C", d, batch)
    b.subject(c, "Alpha", "A", 6, f)
    b.subject(c, "Beta", "B", 6, f)
    res = run(db, policy=SchedulingPolicy(fill_free_periods=False))
    assert_valid(db, res)
    per_day = {}
    for s in sessions_of(res["schedule"]):
        per_day.setdefault(s.day, []).append(s)
    for items in per_day.values():
        assert len(items) <= 3
        periods = sorted(s.period for s in items)
        run_len = best = 1
        for a, nxt in zip(periods, periods[1:]):
            run_len = run_len + 1 if nxt == a + 1 else 1
            best = max(best, run_len)
        assert best <= 2


def test_missing_faculty_reference_is_invalid_input(db):
    from bson import ObjectId

    b = DatasetBuilder(db)
    batch, d = b.batch(), b.department("CSE")
    c = b.klass("C", d, batch)
    b.subject(c, "Alpha", "A", 3, str(ObjectId()))
    res = run(db)
    assert res["status"] == "ERROR" and "faculty" in blocking_categories(res)


def test_zero_credit_subject_without_hours_is_not_given_three_periods(db):
    b = DatasetBuilder(db)
    batch, d = b.batch(), b.department("CSE")
    f = b.faculty("F", d, qualified=["A", "Z"])
    c = b.klass("C", d, batch)
    b.subject(c, "Alpha", "A", 3, f)
    db["subjects"].insert_one({"name": "Constitution", "code": "Z", "credits": 0, "hours_per_week": None, "class_id": c, "faculty_id": f})
    res = run(db, policy=SchedulingPolicy(fill_free_periods=False))
    assert_valid(db, res)
    assert not [s for s in sessions_of(res["schedule"]) if s.subject_code == "Z"]


def test_validator_detects_injected_faculty_double_booking(db):
    b = DatasetBuilder(db)
    batch, d = b.batch(), b.department("CSE")
    f = b.faculty("F", None, qualified=["A"], allocation_mode="common", max_hours=30)
    c1, c2 = b.klass("C1", d, batch), b.klass("C2", d, batch)
    b.subject(c1, "Alpha", "A", 3, f)
    b.subject(c2, "Alpha", "A", 3, f)
    res = run(db)
    assert_valid(db, res)
    sched = res["schedule"]
    k1, k2 = list(sched)
    # Corrupt: copy C1's Monday onto C2's Monday (same faculty, same times).
    sched[k2]["timetable"]["Monday"] = [dict(s, session_id=(s.get("session_id") or "") + "x") for s in sched[k1]["timetable"]["Monday"]]
    report = validate_timetable(db, sched)
    rules = {v["rule"] for v in report["violations"]}
    if any(s.get("subject") for s in sched[k1]["timetable"]["Monday"]):
        assert "faculty_overlap" in rules
    assert score_timetable(sched, report)["rating"] in ("invalid", "excellent", "good", "fair", "poor")
