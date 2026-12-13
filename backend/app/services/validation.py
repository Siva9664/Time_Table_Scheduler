"""Independent timetable validation engine.

Validates a timetable using ONLY the saved academic inputs (MongoDB) and the
scheduled teaching events — never the solver's internal state. A timetable is
valid only if it has no ``error`` violations; only valid timetables can be
published.

Each violation carries: id, severity, rule, affected resource / department /
class / subject, day and time, expected vs actual, explanation and a
recommended correction.
"""

from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from bson import ObjectId

from .academic_policy import SchedulingPolicy, required_weekly_hours
from .faculty_eligibility import EligibilityIndex
from .resource_calendar import (
    Session,
    build_calendar,
    intervals_overlap,
    iter_sessions,
    faculty_name_index,
)


def _s(v: Any) -> str:
    return str(v) if v is not None else ""


def _fmt(minutes: int) -> str:
    h, m = divmod(int(minutes), 60)
    suffix = "AM" if h < 12 else "PM"
    return f"{(h % 12) or 12}:{m:02d} {suffix}"


def _when(s: Session) -> str:
    return f"{s.day.capitalize()} {_fmt(s.start)}-{_fmt(s.end)}"


def _find_many(db, coll: str, ids: Iterable[str]) -> Dict[str, Dict[str, Any]]:
    ids = {i for i in ids if i}
    if not ids:
        return {}
    oids = [ObjectId(i) for i in ids if ObjectId.is_valid(i)]
    raw = [i for i in ids if not ObjectId.is_valid(i)]
    query = {"_id": {"$in": oids + raw}}
    return {_s(d["_id"]): d for d in db[coll].find(query)}


class _Violations:
    def __init__(self):
        self.items: List[Dict[str, Any]] = []

    def add(self, severity: str, rule: str, explanation: str, **kw):
        item = {
            "id": f"V{len(self.items) + 1:03d}",
            "severity": severity,
            "rule": rule,
            "explanation": explanation,
        }
        item.update({k: v for k, v in kw.items() if v not in (None, "")})
        self.items.append(item)


def _faculty_slot_blocked(fac: Dict[str, Any], s: Session) -> Optional[str]:
    days = fac.get("available_days")
    if isinstance(days, list) and days and s.day not in {_s(d).lower() for d in days}:
        return f"available only on {', '.join(days)}"
    for slot in fac.get("unavailable_slots") or []:
        if not isinstance(slot, dict):
            continue
        sday = _s(slot.get("day") or slot.get("day_name")).lower()
        if sday and sday != s.day:
            continue
        st, en = slot.get("start") or slot.get("start_time"), slot.get("end") or slot.get("end_time")
        if st and en:
            try:
                h1, m1 = map(int, str(st).split(":"))
                h2, m2 = map(int, str(en).split(":"))
            except ValueError:
                continue
            if intervals_overlap(s.start, s.end, h1 * 60 + m1, h2 * 60 + m2):
                return f"unavailable {sday or 'daily'} {st}-{en}"
        elif slot.get("period") is not None or slot.get("periods"):
            periods = {slot.get("period")} if slot.get("period") is not None else set(slot.get("periods") or [])
            try:
                if s.period is not None and int(s.period) in {int(p) for p in periods}:
                    return f"unavailable in period {s.period}"
            except (TypeError, ValueError):
                continue
        elif sday:
            return f"unavailable all day on {sday}"
    return None


def validate_timetable(  # noqa: C901 - a flat list of independent rules
    db,
    schedule_data: Dict[str, Any],
    *,
    timetable_id: Optional[str] = None,
    term_key: Optional[str] = None,
    policy: Optional[SchedulingPolicy] = None,
    check_commitments: bool = True,
    commitment_source: str = "published",
) -> Dict[str, Any]:
    policy = policy or SchedulingPolicy()
    v = _Violations()
    doc = {"_id": timetable_id or "candidate", "schedule_data": schedule_data or {}}

    faculty_all = list(db["faculty"].find({}))
    faculty = {_s(f["_id"]): f for f in faculty_all}
    name_idx = faculty_name_index(faculty_all)
    sessions = list(iter_sessions(doc, name_idx))

    class_ids = {
        _s(c.get("class_id")) or k[len("class_"):]
        for k, c in (schedule_data or {}).items()
        if isinstance(c, dict)
    }
    classes = _find_many(db, "classes", class_ids)
    departments = {_s(d["_id"]): d.get("name", "") for d in db["departments"].find({})}
    subjects_by_class: Dict[str, List[Dict[str, Any]]] = {}
    for sub in db["subjects"].find({"class_id": {"$in": list(class_ids)}}):
        subjects_by_class.setdefault(_s(sub.get("class_id")), []).append(sub)
    subject_by_id = {_s(s["_id"]): s for subs in subjects_by_class.values() for s in subs}
    rooms = {_s(r["_id"]): r for r in db["rooms"].find({})}
    mapped = list(db["subjects"].find({"faculty_id": {"$nin": [None, ""]}}, {"faculty_id": 1, "code": 1, "source_subject_id": 1}))
    elig = EligibilityIndex(faculty_all, mapped)
    groups = list(db["combined_groups"].find({})) if "combined_groups" in db.list_collection_names() else []
    approved_sets = [
        frozenset(_s(m) for m in g.get("subject_ids") or [])
        for g in groups
        if g.get("approved") is True
    ]

    def class_name(cid: str) -> str:
        c = classes.get(cid)
        return f"{c.get('name', '')} {c.get('section') or ''}".strip() if c else cid

    def dept_of(cid: str) -> str:
        c = classes.get(cid)
        return departments.get(_s(c.get("department_id")), "") if c else ""

    # ── Group sessions into teaching events ──────────────────────────────
    events: Dict[str, List[Session]] = {}
    for s in sessions:
        events.setdefault(s.event_key, []).append(s)

    # ── Class / student-group overlaps & duplicates ──────────────────────
    by_class: Dict[str, List[Session]] = {}
    for s in sessions:
        by_class.setdefault(s.class_id, []).append(s)
    for cid, items in by_class.items():
        items.sort(key=lambda x: (x.day, x.start))
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                a, b = items[i], items[j]
                if a.day != b.day:
                    break
                if intervals_overlap(a.start, a.end, b.start, b.end):
                    v.add(
                        "error",
                        "class_overlap",
                        f"{class_name(cid)} has two sessions at the same time: {a.subject} and {b.subject}.",
                        affected_class=class_name(cid),
                        affected_department=dept_of(cid),
                        day_time=_when(a),
                        expected="one session per student group at a time",
                        actual=f"{a.subject} / {b.subject}",
                        recommendation="Move one of the sessions to a free period.",
                    )

    # ── Faculty and room overlaps (event level) ──────────────────────────
    def overlap_check(key_fn, rule, label):
        per: Dict[str, List[Tuple[str, Session]]] = {}
        for ek, items in events.items():
            k = key_fn(items[0])
            if k:
                per.setdefault(k, []).append((ek, items[0]))
        for res, evs in per.items():
            evs.sort(key=lambda x: (x[1].day, x[1].start))
            for i in range(len(evs)):
                for j in range(i + 1, len(evs)):
                    (ka, a), (kb, b) = evs[i], evs[j]
                    if a.day != b.day:
                        break
                    if ka != kb and intervals_overlap(a.start, a.end, b.start, b.end):
                        name = label(a)
                        v.add(
                            "error",
                            rule,
                            f"{name} is booked twice at {_when(a)}: {a.subject} ({class_name(a.class_id)}) "
                            f"and {b.subject} ({class_name(b.class_id)}).",
                            affected_resource=name,
                            affected_class=f"{class_name(a.class_id)}, {class_name(b.class_id)}",
                            day_time=_when(a),
                            expected="one teaching event at a time",
                            actual="two separate events",
                            recommendation="Move one session, or approve a combined lecture if the "
                            "syllabus is genuinely shared.",
                        )

    overlap_check(lambda s: s.faculty_id, "faculty_overlap", lambda s: faculty.get(s.faculty_id, {}).get("name", s.faculty))
    overlap_check(lambda s: s.room_id, "room_overlap", lambda s: s.room or rooms.get(s.room_id, {}).get("name", s.room_id))

    # ── Combined-session correctness & room capacity ─────────────────────
    for ek, items in events.items():
        head = items[0]
        cids = {s.class_id for s in items}
        students = 0
        for cid in cids:
            try:
                students += int((classes.get(cid) or {}).get("student_count") or 0)
            except (TypeError, ValueError):
                pass
        if len(cids) > 1:
            members = frozenset(s.subject_id for s in items)
            if not any(members <= g for g in approved_sets):
                v.add(
                    "error",
                    "unauthorized_combined_session",
                    f"{head.subject} at {_when(head)} is taught to {', '.join(sorted(class_name(c) for c in cids))} "
                    "together without an approved combined group.",
                    affected_subject=head.subject,
                    day_time=_when(head),
                    recommendation="Approve a combined group for these classes or schedule them separately.",
                )
            if len({(s.start, s.end, s.day) for s in items}) > 1 or len({s.faculty_id for s in items}) > 1:
                v.add(
                    "error",
                    "combined_session_mismatch",
                    f"Combined session {head.subject} does not share one time and one faculty member.",
                    affected_subject=head.subject,
                    day_time=_when(head),
                )
        room = rooms.get(head.room_id) if head.room_id else None
        if head.room_id and not room:
            v.add(
                "error",
                "room_missing",
                f"{head.subject} at {_when(head)} uses a room that no longer exists.",
                affected_subject=head.subject,
                day_time=_when(head),
                recommendation="Regenerate the affected sessions.",
            )
        if room:
            cap = room.get("capacity")
            try:
                cap = int(cap) if cap is not None else None
            except (TypeError, ValueError):
                cap = None
            if cap is not None and students and cap < students:
                v.add(
                    "error",
                    "room_capacity",
                    f"{room.get('name')} holds {cap} but {head.subject} at {_when(head)} has {students} students.",
                    affected_resource=room.get("name"),
                    affected_subject=head.subject,
                    day_time=_when(head),
                    expected=f"capacity ≥ {students}",
                    actual=cap,
                    recommendation="Use a larger room or split the group.",
                )
            rtype = str(room.get("room_type") or "lecture").lower()
            if head.is_lab and rtype != "lab" and not policy.allow_lab_in_non_lab_room:
                v.add(
                    "error",
                    "lab_room_type",
                    f"Lab {head.subject} at {_when(head)} is placed in non-lab room {room.get('name')}.",
                    affected_resource=room.get("name"),
                    affected_subject=head.subject,
                    day_time=_when(head),
                    recommendation="Assign a compatible lab room.",
                )

    # ── Faculty identity, qualification, availability ────────────────────
    for ek, items in events.items():
        s = items[0]
        if not s.faculty_id:
            if s.faculty and s.faculty != "TBA":
                v.add(
                    "warning",
                    "faculty_identity",
                    f"Faculty '{s.faculty}' for {s.subject} could not be matched to a unique faculty record "
                    "(missing or duplicated name).",
                    affected_subject=s.subject,
                    day_time=_when(s),
                )
            else:
                v.add("error", "faculty_missing", f"{s.subject} at {_when(s)} has no faculty.", affected_subject=s.subject, day_time=_when(s))
            continue
        fac = faculty.get(s.faculty_id)
        if not fac:
            v.add(
                "error",
                "faculty_missing",
                f"{s.subject} at {_when(s)} is assigned to a faculty member who no longer exists.",
                affected_subject=s.subject,
                affected_class=class_name(s.class_id),
                day_time=_when(s),
                recommendation="Assign a substitute or regenerate the affected sessions.",
            )
            continue
        for item in items:
            sub = subject_by_id.get(item.subject_id)
            if not sub:
                continue
            assigned = _s(sub.get("faculty_id"))
            if assigned and assigned != item.faculty_id and not item.extra.get("substitution"):
                v.add(
                    "error",
                    "faculty_assignment_changed",
                    f"{item.subject} for {class_name(item.class_id)} is scheduled with {fac.get('name')} but the "
                    f"subject is now assigned to {faculty.get(assigned, {}).get('name', assigned)}.",
                    affected_subject=item.subject,
                    affected_class=class_name(item.class_id),
                    day_time=_when(item),
                    recommendation="Regenerate the affected sessions (incremental regeneration).",
                )
            elif not assigned:
                cls = classes.get(item.class_id)
                ok = any(_s(c["faculty"]["_id"]) == item.faculty_id for c in elig.eligible_candidates(sub, cls))
                if not ok:
                    reasons = elig.explain_ineligibility(item.faculty_id, sub, cls)
                    v.add(
                        "error",
                        "faculty_not_qualified",
                        f"{fac.get('name')} is not an authorised, qualified teacher of {item.subject} for "
                        f"{class_name(item.class_id)}: {'; '.join(reasons)}.",
                        affected_resource=fac.get("name"),
                        affected_subject=item.subject,
                        affected_class=class_name(item.class_id),
                        recommendation="Map the subject to a qualified faculty member.",
                    )
        why = _faculty_slot_blocked(fac, s)
        if why:
            v.add(
                "error",
                "faculty_unavailable",
                f"{fac.get('name')} teaches {s.subject} at {_when(s)} but is {why}.",
                affected_resource=fac.get("name"),
                affected_subject=s.subject,
                day_time=_when(s),
                recommendation="Move the session or assign a substitute.",
            )

    # ── Workload (events counted once) incl. other timetables ────────────
    calendar = None
    if check_commitments:
        calendar = build_calendar(
            db,
            term_key,
            exclude_class_ids=class_ids,
            exclude_timetable_ids=[timetable_id] if timetable_id else [],
            source=commitment_source,
        )
    weekly: Dict[str, Set[str]] = {}
    daily: Dict[Tuple[str, str], Set[str]] = {}
    for ek, items in events.items():
        s = items[0]
        if s.faculty_id:
            weekly.setdefault(s.faculty_id, set()).add(ek)
            daily.setdefault((s.faculty_id, s.day), set()).add(ek)
    for fid, evs in weekly.items():
        fac = faculty.get(fid)
        if not fac:
            continue
        max_h = fac.get("max_hours_per_week")
        try:
            max_h = int(max_h) if max_h is not None else policy.default_faculty_max_hours_per_week
        except (TypeError, ValueError):
            max_h = policy.default_faculty_max_hours_per_week
        other = calendar.faculty_committed_events(fid) if calendar else 0
        total = len(evs) + other
        if policy.enforce_faculty_weekly_limit and total > max_h:
            v.add(
                "error",
                "faculty_weekly_workload",
                f"{fac.get('name')} teaches {total} periods per week"
                + (f" ({other} in other timetables)" if other else "")
                + f", above the limit of {max_h}.",
                affected_resource=fac.get("name"),
                expected=f"≤ {max_h}",
                actual=total,
                recommendation="Reassign sessions to another qualified faculty member.",
            )
        dmax = fac.get("max_hours_per_day")
        if dmax not in (None, ""):
            for (f2, day), devs in daily.items():
                if f2 != fid:
                    continue
                other_d = calendar.faculty_committed_events(fid, day) if calendar else 0
                if len(devs) + other_d > int(dmax):
                    v.add(
                        "error",
                        "faculty_daily_workload",
                        f"{fac.get('name')} teaches {len(devs) + other_d} periods on {day.capitalize()}, above the daily limit of {dmax}.",
                        affected_resource=fac.get("name"),
                        expected=f"≤ {dmax}",
                        actual=len(devs) + other_d,
                    )

    # ── Global commitments (other departments/timetables) ────────────────
    if calendar:
        for ek, items in events.items():
            s = items[0]
            if s.faculty_id:
                for c in calendar.faculty_conflicts(s.faculty_id, s.day, s.start, s.end):
                    v.add(
                        "error",
                        "global_faculty_conflict",
                        f"{faculty.get(s.faculty_id, {}).get('name', s.faculty)} teaches {s.subject} "
                        f"({class_name(s.class_id)}) at {_when(s)} but already teaches {c.subject} for "
                        f"{c.class_name} then in another timetable.",
                        affected_resource=faculty.get(s.faculty_id, {}).get("name", s.faculty),
                        day_time=_when(s),
                        recommendation="Regenerate with global commitments, or adjust the other timetable.",
                    )
            if s.room_id:
                for c in calendar.room_conflicts(s.room_id, s.day, s.start, s.end):
                    v.add(
                        "error",
                        "global_room_conflict",
                        f"Room {s.room} is used for {s.subject} at {_when(s)} and for {c.subject} "
                        f"({c.class_name}) in another timetable.",
                        affected_resource=s.room,
                        day_time=_when(s),
                    )

    # ── Contact hours & lab blocks ───────────────────────────────────────
    count: Dict[Tuple[str, str], int] = {}
    lab_days: Dict[Tuple[str, str], Dict[str, List[Session]]] = {}
    for s in sessions:
        count[(s.class_id, s.subject_id)] = count.get((s.class_id, s.subject_id), 0) + 1
        if s.is_lab:
            lab_days.setdefault((s.class_id, s.subject_id), {}).setdefault(s.day, []).append(s)
    for cid, subs in subjects_by_class.items():
        for sub in subs:
            sid = _s(sub["_id"])
            need = required_weekly_hours(sub)
            got = count.get((cid, sid), 0)
            if got < need:
                v.add(
                    "error",
                    "missing_contact_hours",
                    f"{sub.get('name')} for {class_name(cid)} has {got} of {need} required weekly periods.",
                    affected_subject=sub.get("name"),
                    affected_class=class_name(cid),
                    affected_department=dept_of(cid),
                    expected=need,
                    actual=got,
                    recommendation="Regenerate; required contact hours are never reduced automatically.",
                )
            elif sub.get("requires_lab") and got > need:
                v.add(
                    "error",
                    "excess_lab_hours",
                    f"Lab {sub.get('name')} for {class_name(cid)} has {got} periods; exactly {need} are required.",
                    affected_subject=sub.get("name"),
                    affected_class=class_name(cid),
                    expected=need,
                    actual=got,
                )
            elif got > need and not policy.fill_free_periods:
                v.add(
                    "warning",
                    "extra_contact_hours",
                    f"{sub.get('name')} for {class_name(cid)} has {got} periods ({need} required).",
                    affected_subject=sub.get("name"),
                    affected_class=class_name(cid),
                )
    for s in sessions:
        if s.subject_id and s.subject_id not in subject_by_id:
            v.add(
                "error",
                "subject_missing",
                f"{s.subject} at {_when(s)} for {class_name(s.class_id)} is no longer mapped to this class.",
                affected_subject=s.subject,
                affected_class=class_name(s.class_id),
                day_time=_when(s),
                recommendation="Regenerate the affected class.",
            )
    for (cid, sid), per_day in lab_days.items():
        if len(per_day) > 1:
            v.add(
                "warning",
                "lab_split_across_days",
                f"Lab {subject_by_id.get(sid, {}).get('name', sid)} for {class_name(cid)} is split across "
                f"{len(per_day)} days.",
                affected_class=class_name(cid),
            )
        for day, items in per_day.items():
            items.sort(key=lambda x: x.start)
            periods = [x.period for x in items if x.period is not None]
            if periods and max(periods) - min(periods) + 1 != len(periods):
                v.add(
                    "error",
                    "lab_not_consecutive",
                    f"Lab {items[0].subject} for {class_name(cid)} on {day.capitalize()} is not in consecutive periods.",
                    affected_class=class_name(cid),
                    affected_subject=items[0].subject,
                )

    errors = sum(1 for i in v.items if i["severity"] == "error")
    warnings = sum(1 for i in v.items if i["severity"] == "warning")
    return {
        "valid": errors == 0,
        "errors": errors,
        "warnings": warnings,
        "violations": v.items,
        "checked": {
            "sessions": len(sessions),
            "teaching_events": len(events),
            "classes": len(class_ids),
            "commitments_from": (calendar.source_timetables if calendar else []),
        },
    }
