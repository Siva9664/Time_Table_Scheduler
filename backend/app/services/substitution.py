"""Temporary substitution management.

A substitution covers specific sessions of a *published* timetable on a
specific date. It never changes the permanent subject→faculty assignment and
never edits the published timetable; it is stored separately
(``substitutions``) and must be approved by an administrator before it is in
effect.

Candidate substitutes must be qualified and authorised for the subject/class,
free at that exact interval (availability, other published timetables and
already-approved substitutions on that date) and within their weekly/daily
workload limits. Candidates are ranked and every rejection is explained.
"""

from datetime import datetime
from typing import Any, Dict, List, Optional

from bson import ObjectId

from .academic_policy import SchedulingPolicy
from .faculty_eligibility import EligibilityIndex
from .resource_calendar import build_calendar, intervals_overlap
from .validation import _faculty_slot_blocked

WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def _s(v: Any) -> str:
    return str(v) if v is not None else ""


def _fmt(m: int) -> str:
    h, mm = divmod(int(m), 60)
    return f"{(h % 12) or 12}:{mm:02d} {'AM' if h < 12 else 'PM'}"


def _day_of(date: Optional[str], day: Optional[str]) -> str:
    if day:
        return day.strip().lower()
    if date:
        return WEEKDAYS[datetime.strptime(date, "%Y-%m-%d").weekday()]
    raise ValueError("Provide a date (YYYY-MM-DD) or a weekday name.")


def suggest_substitutes(
    db,
    faculty_id: str,
    *,
    date: Optional[str] = None,
    day: Optional[str] = None,
    start_min: Optional[int] = None,
    end_min: Optional[int] = None,
    term_key: Optional[str] = None,
    policy: Optional[SchedulingPolicy] = None,
    max_candidates: int = 5,
) -> Dict[str, Any]:
    policy = policy or SchedulingPolicy()
    weekday = _day_of(date, day)
    calendar = build_calendar(db, term_key, source="published")
    faculty_all = list(db["faculty"].find({}))
    faculty = {_s(f["_id"]): f for f in faculty_all}
    absent = faculty.get(_s(faculty_id))
    if not absent:
        raise ValueError("Faculty not found")
    mapped = list(db["subjects"].find({"faculty_id": {"$nin": [None, ""]}}, {"faculty_id": 1, "code": 1, "source_subject_id": 1}))
    elig = EligibilityIndex(faculty_all, mapped)

    # Approved substitutions already in force on that date occupy faculty too.
    approved = list(db["substitutions"].find({"status": "approved", "date": date})) if date else []

    def busy_with_substitution(fid: str, start: int, end: int) -> bool:
        return any(
            _s(a.get("substitute_faculty_id")) == fid
            and intervals_overlap(start, end, a.get("start_min", 0), a.get("end_min", 0))
            for a in approved
        )

    sessions = [
        s
        for s in calendar.faculty_busy.get(_s(faculty_id), [])
        if s.day == weekday
        and (start_min is None or s.end > start_min)
        and (end_min is None or s.start < end_min)
    ]
    # One entry per teaching event (combined lectures need one substitute).
    events: Dict[str, List[Any]] = {}
    for s in sessions:
        events.setdefault(s.event_key, []).append(s)

    results = []
    for ek, items in sorted(events.items(), key=lambda kv: kv[1][0].start):
        s = items[0]
        subject = db["subjects"].find_one({"_id": ObjectId(s.subject_id)}) if ObjectId.is_valid(s.subject_id) else None
        cls_docs = [db["classes"].find_one({"_id": ObjectId(i.class_id)}) if ObjectId.is_valid(i.class_id) else None for i in items]
        subject_doc = subject or {"name": s.subject, "code": s.subject_code, "requires_lab": s.is_lab}
        # Eligible for EVERY participating class.
        eligible = None
        for cls in cls_docs:
            ids = {_s(c["faculty"]["_id"]): c["evidence"] for c in elig.eligible_candidates(subject_doc, cls)}
            eligible = ids if eligible is None else {k: v for k, v in eligible.items() if k in ids}
        eligible = eligible or {}
        ranked, rejected = [], {}
        for fid, evidence in eligible.items():
            if fid == _s(faculty_id):
                continue
            fac = faculty[fid]
            why = _faculty_slot_blocked(fac, s)
            if why:
                rejected[fac.get("name")] = why
                continue
            clash = calendar.faculty_conflicts(fid, weekday, s.start, s.end)
            if clash:
                rejected[fac.get("name")] = f"teaching {clash[0].subject} for {clash[0].class_name}"
                continue
            if busy_with_substitution(fid, s.start, s.end):
                rejected[fac.get("name")] = "already substituting at this time"
                continue
            load = calendar.faculty_committed_events(fid)
            try:
                max_h = int(fac.get("max_hours_per_week")) if fac.get("max_hours_per_week") is not None else policy.default_faculty_max_hours_per_week
            except (TypeError, ValueError):
                max_h = policy.default_faculty_max_hours_per_week
            if load + 1 > max_h:
                rejected[fac.get("name")] = f"weekly workload full ({load}/{max_h})"
                continue
            day_load = calendar.faculty_committed_events(fid, weekday) + sum(
                1 for a in approved if _s(a.get("substitute_faculty_id")) == fid
            )
            dmax = fac.get("max_hours_per_day")
            if dmax not in (None, "") and day_load + 1 > int(dmax):
                rejected[fac.get("name")] = f"daily limit reached ({day_load}/{dmax})"
                continue
            same_dept = any(cls and _s(cls.get("department_id")) == _s(fac.get("department_id")) for cls in cls_docs)
            score = (40 if evidence == "verified_mapping" else 30) + (10 if same_dept else 0) + max(0, max_h - load)
            ranked.append(
                {
                    "faculty_id": fid,
                    "faculty": fac.get("name"),
                    "score": score,
                    "evidence": evidence,
                    "weekly_load": f"{load}/{max_h}",
                    "same_department": same_dept,
                }
            )
        ranked.sort(key=lambda c: (-c["score"], c["faculty"]))
        explanation = None
        if not ranked:
            if not eligible:
                explanation = (
                    f"No other faculty member is both qualified for {s.subject} and authorised for "
                    f"{', '.join(i.class_name for i in items)}."
                )
            else:
                explanation = "Every qualified faculty member is unavailable: " + "; ".join(
                    f"{n} – {r}" for n, r in sorted(rejected.items())
                )
        results.append(
            {
                "event_key": ek,
                "timetable_id": s.timetable_id,
                "session_id": s.session_id,
                "subject": s.subject,
                "subject_id": s.subject_id,
                "classes": [i.class_name for i in items],
                "class_ids": [i.class_id for i in items],
                "day": weekday,
                "start_min": s.start,
                "end_min": s.end,
                "time": f"{_fmt(s.start)} - {_fmt(s.end)}",
                "room": s.room,
                "candidates": ranked[:max_candidates],
                "rejected": rejected,
                "explanation": explanation,
            }
        )
    return {
        "faculty_id": _s(faculty_id),
        "faculty": absent.get("name"),
        "date": date,
        "day": weekday,
        "affected_sessions": results,
        "uncovered": sum(1 for r in results if not r["candidates"]),
    }


def propose_substitution(db, payload: Dict[str, Any], user: Optional[str] = None) -> str:
    required = ["timetable_id", "absent_faculty_id", "substitute_faculty_id", "date", "start_min", "end_min"]
    missing = [k for k in required if payload.get(k) in (None, "")]
    if missing:
        raise ValueError(f"Missing fields: {', '.join(missing)}")
    doc = {k: payload.get(k) for k in required + ["subject_id", "session_id", "class_ids", "day", "reason"]}
    doc.update({"status": "proposed", "proposed_by": user, "created_at": datetime.utcnow()})
    return str(db["substitutions"].insert_one(doc).inserted_id)


def decide_substitution(db, substitution_id: str, approve: bool, user: Optional[str] = None) -> Dict[str, Any]:
    oid = ObjectId(substitution_id) if ObjectId.is_valid(substitution_id) else substitution_id
    sub = db["substitutions"].find_one({"_id": oid})
    if not sub:
        raise ValueError("Substitution not found")
    if sub.get("status") != "proposed":
        raise ValueError(f"Substitution is already {sub.get('status')}")
    if approve:
        # Re-check the substitute is still free (another approval may have landed).
        clash = db["substitutions"].find_one(
            {
                "_id": {"$ne": oid},
                "status": "approved",
                "date": sub.get("date"),
                "substitute_faculty_id": sub.get("substitute_faculty_id"),
                "start_min": {"$lt": sub.get("end_min")},
                "end_min": {"$gt": sub.get("start_min")},
            }
        )
        if clash:
            raise ValueError("The substitute is already approved for another session at this time.")
    status = "approved" if approve else "rejected"
    db["substitutions"].update_one(
        {"_id": oid, "status": "proposed"},
        {"$set": {"status": status, "decided_by": user, "decided_at": datetime.utcnow()}},
    )
    return {"id": substitution_id, "status": status}
