"""Pre-generation resource demand & feasibility analysis.

Runs on the data a TimetableScheduler has loaded, *before* the CP-SAT model is
built. Every check is a necessary condition, so a failure is a proof of
infeasibility; passing every check does NOT prove feasibility (reported as
``feasibility_unknown``). Required contact hours and workload limits are never
modified here — the report explains shortages and suggests corrections.

Status values (most severe first):
    invalid_input      – data is inconsistent / incomplete
    proven_infeasible  – a necessary condition is violated
    potential_shortage – feasible on capacity, but resources are nearly exhausted
    feasibility_unknown – no blocking issue detected; the solver decides
After solving, the API reports known_feasible / solver_timeout.
"""

from typing import Any, Dict, List, Tuple

from ortools.graph.python import max_flow

SEVERITY_ORDER = {"invalid_input": 0, "proven_infeasible": 1, "potential_shortage": 2, "info": 3}
NEAR_CAPACITY = 0.9


def _s(v: Any) -> str:
    return str(v) if v is not None else ""


class _Report:
    def __init__(self):
        self.issues: List[Dict[str, Any]] = []
        self._n = 0

    def add(self, kind: str, category: str, message: str, **kw):
        self._n += 1
        issue = {
            "id": f"F{self._n:03d}",
            "severity": kind,
            "category": category,
            "message": message,
        }
        issue.update({k: v for k, v in kw.items() if v is not None})
        self.issues.append(issue)
        return issue


def _max_non_overlapping(intervals: List[Tuple[int, int]]) -> int:
    """Classic interval scheduling: max number of pairwise disjoint intervals."""
    count, last_end = 0, None
    for start, end in sorted(set(intervals), key=lambda iv: iv[1]):
        if last_end is None or start >= last_end:
            count += 1
            last_end = end
    return count


def analyze_feasibility(sched) -> Dict[str, Any]:  # noqa: C901 - linear list of checks
    rep = _Report()
    days = sched.working_days
    intervals_by_class = {
        sched._id_str(c.id): sched._get_class_period_intervals(c) for c in sched.classes
    }
    dept_name = {d.id: d.name for d in sched.departments}
    class_label = {
        sched._id_str(c.id): sched._class_display_name(c) for c in sched.classes
    }

    # ── Teaching units: a combined group is ONE event for faculty & room ──
    units = []  # (leader_subject, members)
    for sub in sched.subjects:
        if sched._is_group_follower(sub):
            continue
        group = sched.group_of_subject.get(sched._id_str(sub.id))
        members = [sched.subject_by_id[m] for m in group["members"]] if group else [sub]
        units.append((sub, members))

    for msg in sched.combined_group_errors:
        rep.add("info", "combined_class", msg)

    # ── 1. Data integrity ─────────────────────────────────────────────────
    for cid, ivs in intervals_by_class.items():
        if not ivs:
            rep.add(
                "invalid_input",
                "calendar",
                f"{class_label[cid]} has no teaching periods: its batch timings leave no "
                "period between breaks.",
                affected_class=class_label[cid],
                suggestions=["Fix the batch start/end time, period duration or breaks."],
            )

    for sub in sched.subjects:
        fid = sched._id_str(sub.faculty_id)
        if fid and fid not in sched.faculty_by_id:
            rep.add(
                "invalid_input",
                "faculty",
                f"Subject {sub.name} ({sub.code}) for {class_label.get(sched._id_str(sub.class_id), '?')} "
                "references a faculty member who no longer exists.",
                affected_subject=sub.name,
                affected_class=class_label.get(sched._id_str(sub.class_id)),
                suggestions=["Re-map the subject to an existing qualified faculty member."],
            )

    if sched.rooms:
        for sub, members in units:
            if not sched._candidate_rooms_for_subject(sub):
                need = sched._group_student_count(sub)
                kind = "lab" if sub.requires_lab else "lecture"
                rep.add(
                    "invalid_input",
                    "room",
                    f"No {kind} room can host {sub.name} for "
                    f"{', '.join(class_label.get(sched._id_str(m.class_id), '?') for m in members)}"
                    + (f" ({need} students)" if need else "")
                    + ".",
                    affected_subject=sub.name,
                    expected=f"{kind} room with capacity ≥ {need}" if need else f"{kind} room",
                    actual="none available",
                    suggestions=[
                        f"Add a {kind} room with enough capacity",
                        "Split the class into lab batches" if sub.requires_lab else "Use a larger room",
                    ],
                )

    # ── 2. Class demand vs available periods ─────────────────────────────
    for cls in sched.classes:
        cid = sched._id_str(cls.id)
        subs = [s for s in sched.subjects if sched._id_str(s.class_id) == cid]
        demand = sum(sched._effective_hours(s) for s in subs)
        slots = len(days) * len(intervals_by_class.get(cid, []))
        if demand > slots:
            rep.add(
                "proven_infeasible",
                "class_capacity",
                f"{class_label[cid]} needs {demand} periods per week but only {slots} teaching "
                f"periods exist ({len(days)} days × {len(intervals_by_class.get(cid, []))}). "
                f"{demand - slots} period(s) cannot be placed.",
                affected_class=class_label[cid],
                affected_department=dept_name.get(cls.department_id),
                expected=demand,
                actual=slots,
                suggestions=[
                    "Add working days or periods per day",
                    "Review subject weekly hours with the academic office",
                ],
            )
        elif slots and demand / slots >= 1.0 and demand:
            rep.add(
                "info",
                "class_capacity",
                f"{class_label[cid]} uses every teaching period ({demand}/{slots}); there is no slack.",
                affected_class=class_label[cid],
            )

    # ── 3. Per-faculty workload and availability ─────────────────────────
    demand_by_fac: Dict[str, int] = {}
    units_by_fac: Dict[str, list] = {}
    for sub, members in units:
        fid = sched._id_str(sub.faculty_id)
        if not fid:
            continue
        demand_by_fac[fid] = demand_by_fac.get(fid, 0) + sched._effective_hours(sub)
        units_by_fac.setdefault(fid, []).append((sub, members))

    faculty_rows = []
    for fid, demand in demand_by_fac.items():
        fac = sched.faculty_by_id.get(fid)
        if not fac:
            continue
        max_h = sched._faculty_max_hours(fac)
        committed = sched.calendar.faculty_committed_events(fid)
        remaining = max(0, max_h - committed)
        # Upper bound on events: disjoint available intervals per day.
        bound = 0
        for d_idx, day in enumerate(days):
            if sched._faculty_day_blocked(fac, day):
                continue
            ivs = []
            for sub, _members in units_by_fac[fid]:
                cls = sched.class_map.get(sched._id_str(sub.class_id))
                for p_idx, (st, en) in enumerate(intervals_by_class.get(sched._id_str(cls.id), []) if cls else []):
                    if sched._is_faculty_unavailable(fac, d_idx, day, p_idx, st, en):
                        continue
                    if sched.calendar.faculty_conflicts(fid, day, st, en):
                        continue
                    ivs.append((st, en))
            day_bound = _max_non_overlapping(ivs)
            if fac.max_hours_per_day not in (None, ""):
                try:
                    day_bound = min(
                        day_bound,
                        max(0, int(fac.max_hours_per_day) - sched.calendar.faculty_committed_events(fid, day)),
                    )
                except (TypeError, ValueError):
                    pass
            bound += day_bound
        row = {
            "faculty_id": fid,
            "faculty": fac.name,
            "required": demand,
            "max_per_week": max_h,
            "committed_elsewhere": committed,
            "remaining_capacity": remaining,
            "available_slots": bound,
            "utilisation": round(demand / remaining, 3) if remaining else None,
        }
        faculty_rows.append(row)
        subjects_txt = ", ".join(sorted({s.name for s, _ in units_by_fac[fid]}))
        if sched.policy.enforce_faculty_weekly_limit and demand > remaining:
            rep.add(
                "proven_infeasible",
                "faculty_workload",
                f"{fac.name} must teach {demand} periods per week ({subjects_txt}) but has only "
                f"{remaining} remaining capacity (max {max_h}"
                + (f", {committed} already committed in other timetables" if committed else "")
                + f"). {demand - remaining} period(s) over the limit.",
                affected_resource=fac.name,
                expected=f"≤ {remaining}",
                actual=demand,
                suggestions=[
                    "Assign some of these classes to another qualified faculty member",
                    "Approve a combined lecture for classes with a compatible syllabus",
                    "Authorise a workload change (the system never raises limits automatically)",
                ],
            )
        elif demand > bound:
            rep.add(
                "proven_infeasible",
                "faculty_availability",
                f"{fac.name} must teach {demand} periods but is free in at most {bound} "
                "non-overlapping periods across the week (availability, day limits and "
                "existing commitments).",
                affected_resource=fac.name,
                expected=demand,
                actual=bound,
                suggestions=[
                    "Expand the faculty member's availability",
                    "Reassign part of the load to another qualified faculty member",
                ],
            )
        elif remaining and demand / remaining >= NEAR_CAPACITY:
            rep.add(
                "potential_shortage",
                "faculty_workload",
                f"{fac.name} is loaded at {demand}/{remaining} periods ({round(100 * demand / remaining)}%)."
                " Any change in availability may make the timetable infeasible.",
                affected_resource=fac.name,
            )

    # ── 4. Per-subject placement possibilities ───────────────────────────
    for sub, members in units:
        need = sched._effective_hours(sub)
        if need <= 0:
            continue
        fid = sched._id_str(sub.faculty_id)
        fac = sched.faculty_by_id.get(fid) if fid else None
        cls = sched.class_map.get(sched._id_str(sub.class_id))
        ivs = intervals_by_class.get(sched._id_str(cls.id), []) if cls else []
        free_by_day = []
        for d_idx, day in enumerate(days):
            free = []
            for p_idx, (st, en) in enumerate(ivs):
                ok = True
                if fac and (
                    sched._faculty_day_blocked(fac, day)
                    or sched._is_faculty_unavailable(fac, d_idx, day, p_idx, st, en)
                    or sched.calendar.faculty_conflicts(fid, day, st, en)
                ):
                    ok = False
                free.append(ok)
            free_by_day.append(free)
        total_free = sum(sum(f) for f in free_by_day)
        label = ", ".join(class_label.get(sched._id_str(m.class_id), "?") for m in members)
        if total_free < need:
            rep.add(
                "proven_infeasible",
                "subject_slots",
                f"{sub.name} for {label} needs {need} periods but its faculty "
                f"({fac.name if fac else 'unassigned'}) is free in only {total_free} of this class's periods.",
                affected_subject=sub.name,
                affected_class=label,
                expected=need,
                actual=total_free,
                suggestions=["Expand faculty availability", "Assign a different qualified faculty member"],
            )
        elif sub.requires_lab:
            best_run = 0
            for free in free_by_day:
                run = 0
                for ok in free:
                    run = run + 1 if ok else 0
                    best_run = max(best_run, run)
            if best_run < need:
                rep.add(
                    "proven_infeasible",
                    "lab_block",
                    f"Lab {sub.name} for {label} needs {need} consecutive periods on one day, "
                    f"but the longest free run is {best_run}.",
                    affected_subject=sub.name,
                    affected_class=label,
                    expected=f"{need} consecutive periods",
                    actual=best_run,
                    suggestions=["Free a longer block in the faculty calendar", "Split the lab into shorter sessions"],
                )

    # ── 5. Subject-pool demand (shared/common faculty) ───────────────────
    pools: Dict[str, Dict[str, Any]] = {}
    for sub, members in units:
        key = (sched._normalize_match_text(sub.code) or sched._normalize_match_text(sub.name))
        pool = pools.setdefault(
            key, {"subject": sub.name, "code": sub.code, "required": 0, "faculty": set(), "classes": 0}
        )
        pool["required"] += sched._effective_hours(sub)
        pool["classes"] += len(members)
        if sub.faculty_id:
            pool["faculty"].add(sched._id_str(sub.faculty_id))
        elif sched.eligibility is not None:
            cls = sched.class_map.get(sched._id_str(sub.class_id))
            for c in sched.eligibility.eligible_candidates(sub._doc, cls._doc if cls else None):
                pool["faculty"].add(_s(c["faculty"]["_id"]))

    pool_rows = []
    for key, pool in pools.items():
        cap = 0
        for fid in pool["faculty"]:
            fac = sched.faculty_by_id.get(fid)
            if fac:
                cap += max(0, sched._faculty_max_hours(fac) - sched.calendar.faculty_committed_events(fid))
        row = {
            "subject": pool["subject"],
            "code": pool["code"],
            "classes": pool["classes"],
            "required_periods": pool["required"],
            "eligible_faculty": len(pool["faculty"]),
            "faculty_capacity": cap,
        }
        pool_rows.append(row)
        if not pool["faculty"]:
            rep.add(
                "invalid_input",
                "faculty_qualification",
                f"No faculty member is assigned to, or qualified and authorised for, {pool['subject']}"
                f" ({pool['code']}) — {pool['required']} weekly periods across {pool['classes']} class(es).",
                affected_subject=pool["subject"],
                suggestions=[
                    "Record the subject in a faculty member's qualifications",
                    "Map the subject to a faculty member",
                    "Authorise a qualified faculty member from another department (common/selected)",
                ],
            )
        elif sched.policy.enforce_faculty_weekly_limit and pool["required"] > cap:
            n = len(pool["faculty"])
            rep.add(
                "proven_infeasible",
                "faculty_pool",
                f"Only {n} eligible {pool['subject']} faculty member{'s are' if n != 1 else ' is'} "
                f"available. {pool['required']} weekly teaching periods are required, but current "
                f"faculty capacity is {cap} periods. {pool['required'] - cap} additional teaching "
                "periods are required.",
                affected_subject=pool["subject"],
                expected=pool["required"],
                actual=cap,
                suggestions=[
                    "Allocate another qualified faculty member",
                    "Authorise an appropriate workload change",
                    "Introduce academically approved combined classes",
                    "Expand eligible faculty availability",
                ],
            )

    # ── 6. Pooled flow check for unassigned subjects ─────────────────────
    unassigned = [(s, m) for s, m in units if not s.faculty_id]
    if unassigned and sched.eligibility is not None:
        smf = max_flow.SimpleMaxFlow()
        source, sink = 0, 1
        fac_node: Dict[str, int] = {}
        next_node = 2 + len(unassigned)
        assigned_load: Dict[str, int] = {}
        for s, _m in units:
            if s.faculty_id:
                f = sched._id_str(s.faculty_id)
                assigned_load[f] = assigned_load.get(f, 0) + sched._effective_hours(s)
        total = 0
        for idx, (s, _m) in enumerate(unassigned):
            need = sched._effective_hours(s)
            total += need
            smf.add_arc_with_capacity(source, 2 + idx, need)
            cls = sched.class_map.get(sched._id_str(s.class_id))
            for c in sched.eligibility.eligible_candidates(s._doc, cls._doc if cls else None):
                fid = _s(c["faculty"]["_id"])
                if fid not in fac_node:
                    fac_node[fid] = next_node
                    next_node += 1
                    fac = sched.faculty_by_id.get(fid)
                    cap = 0
                    if fac:
                        cap = max(
                            0,
                            sched._faculty_max_hours(fac)
                            - assigned_load.get(fid, 0)
                            - sched.calendar.faculty_committed_events(fid),
                        )
                    smf.add_arc_with_capacity(fac_node[fid], sink, cap)
                smf.add_arc_with_capacity(2 + idx, fac_node[fid], need)
        if smf.solve(source, sink) == smf.OPTIMAL and smf.optimal_flow() < total:
            rep.add(
                "proven_infeasible",
                "faculty_pool",
                f"Unassigned subjects need {total} weekly periods, but qualified faculty can absorb at "
                f"most {smf.optimal_flow()} after their existing assignments.",
                expected=total,
                actual=smf.optimal_flow(),
                suggestions=["Allocate more qualified faculty", "Authorise workload changes"],
            )

    # ── 7. Room capacity (aggregate) ─────────────────────────────────────
    if sched.rooms:
        total_slots = len(days) * max((len(v) for v in intervals_by_class.values()), default=0)
        lab_rooms = [r for r in sched.rooms if sched._room_type(r) == "lab"]
        lab_demand = sum(sched._effective_hours(s) for s, _ in units if s.requires_lab)
        lab_cap = len(lab_rooms) * total_slots
        if lab_demand and lab_rooms:
            busy = sum(len(sched.calendar.room_busy.get(sched._id_str(r.id), [])) for r in lab_rooms)
            free = max(0, lab_cap - busy)
            if lab_demand > free:
                rep.add(
                    "proven_infeasible",
                    "lab_rooms",
                    f"Labs need {lab_demand} room-periods per week but {len(lab_rooms)} lab room(s) offer "
                    f"only {free} free room-periods.",
                    expected=lab_demand,
                    actual=free,
                    suggestions=["Add a lab room", "Schedule labs on additional days"],
                )
            elif free and lab_demand / free >= NEAR_CAPACITY:
                rep.add(
                    "potential_shortage",
                    "lab_rooms",
                    f"Lab rooms are {round(100 * lab_demand / free)}% utilised ({lab_demand}/{free}).",
                )

    # ── Status ───────────────────────────────────────────────────────────
    kinds = {i["severity"] for i in rep.issues}
    if "invalid_input" in kinds:
        status = "invalid_input"
    elif "proven_infeasible" in kinds:
        status = "proven_infeasible"
    elif "potential_shortage" in kinds:
        status = "potential_shortage"
    else:
        status = "feasibility_unknown"

    blocking = [i for i in rep.issues if i["severity"] in ("invalid_input", "proven_infeasible")]
    if blocking:
        headline = blocking[0]["message"]
        if len(blocking) > 1:
            headline += f" (+{len(blocking) - 1} more blocking issue(s))"
    elif status == "potential_shortage":
        headline = "No blocking issue found, but some resources are nearly exhausted."
    else:
        headline = "No blocking issue found. Feasibility is decided by the solver."

    rep.issues.sort(key=lambda i: SEVERITY_ORDER.get(i["severity"], 9))
    return {
        "status": status,
        "headline": headline,
        "issues": rep.issues,
        "metrics": {
            "classes": len(sched.classes),
            "teaching_units": len(units),
            "class_periods_required": sum(sched._effective_hours(s) for s in sched.subjects),
            "faculty_periods_required": sum(sched._effective_hours(s) for s, _ in units),
            "lab_blocks": sum(1 for s, _ in units if s.requires_lab),
            "combined_groups": len(sched.combined_groups),
            "existing_commitments": sum(len(v) for v in sched.calendar.faculty_busy.values()),
        },
        "faculty_demand": sorted(faculty_rows, key=lambda r: -(r["utilisation"] or 0)),
        "subject_pools": sorted(pool_rows, key=lambda r: r["faculty_capacity"] - r["required_periods"]),
    }
