"""Explainable timetable quality scoring (0–100).

Each factor is normalised to [0, 1] and combined with configurable weights.
The calculation and every contributing factor are returned so the UI can show
*why* a timetable scored what it did. Quality only ranks VALID timetables: an
invalid timetable always scores 0 with rating "invalid" — optimisation never
outweighs a mandatory rule. A high score is not a claim of optimality.
"""

from statistics import mean, pstdev
from typing import Any, Dict, List, Optional

from .resource_calendar import iter_sessions

DEFAULT_WEIGHTS = {
    "faculty_load_balance": 15,
    "faculty_idle_time": 15,
    "student_idle_time": 20,
    "subject_distribution": 20,
    "consecutive_teaching": 10,
    "room_stability": 10,
    "first_last_fairness": 10,
}


def _rating(score: float) -> str:
    if score >= 85:
        return "excellent"
    if score >= 70:
        return "good"
    if score >= 50:
        return "fair"
    return "poor"


def score_timetable(
    schedule_data: Dict[str, Any],
    validation: Optional[Dict[str, Any]] = None,
    weights: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    weights = {**DEFAULT_WEIGHTS, **(weights or {})}
    sessions = list(iter_sessions({"_id": "q", "schedule_data": schedule_data or {}}))
    if validation is not None and not validation.get("valid", False):
        return {
            "score": 0,
            "rating": "invalid",
            "explanation": "Invalid timetables are not ranked: fix the blocking violations first.",
            "factors": [],
        }
    if not sessions:
        return {"score": 0, "rating": "empty", "explanation": "No sessions scheduled.", "factors": []}

    # Distinct teaching events per faculty (combined lectures once).
    fac_events: Dict[str, Dict[str, Any]] = {}
    for s in sessions:
        if s.faculty_id:
            fac_events.setdefault(s.faculty_id, {})[s.event_key] = s

    factors: List[Dict[str, Any]] = []

    # 1. Workload balance: coefficient of variation of weekly load.
    loads = [len(v) for v in fac_events.values()]
    cv = (pstdev(loads) / mean(loads)) if len(loads) > 1 and mean(loads) else 0.0
    factors.append(
        {
            "name": "faculty_load_balance",
            "value": round(max(0.0, 1 - cv), 3),
            "detail": f"weekly loads {min(loads) if loads else 0}–{max(loads) if loads else 0} periods (CV {cv:.2f})",
        }
    )

    # 2./5./7. Faculty idle time, long runs, first/last fairness.
    idle_ratios, long_runs, edge_shares = [], 0, []
    class_day_bounds: Dict[tuple, tuple] = {}
    for s in sessions:
        k = (s.class_id, s.day)
        lo, hi = class_day_bounds.get(k, (s.start, s.end))
        class_day_bounds[k] = (min(lo, s.start), max(hi, s.end))
    for fid, evs in fac_events.items():
        per_day: Dict[str, List[Any]] = {}
        for s in evs.values():
            per_day.setdefault(s.day, []).append(s)
        edges = 0
        for day, items in per_day.items():
            items.sort(key=lambda x: x.start)
            span = items[-1].end - items[0].start
            busy = sum(i.end - i.start for i in items)
            if span > 0:
                idle_ratios.append(max(0.0, (span - busy) / span))
            run = 1
            for a, b in zip(items, items[1:]):
                run = run + 1 if b.start - a.end < 10 else 1
                if run > 3:
                    long_runs += 1
            for i in items:
                lo, hi = class_day_bounds.get((i.class_id, i.day), (None, None))
                if i.start == lo or i.end == hi:
                    edges += 1
        edge_shares.append(edges / max(1, len(evs)))
    factors.append(
        {
            "name": "faculty_idle_time",
            "value": round(1 - (mean(idle_ratios) if idle_ratios else 0.0), 3),
            "detail": f"average idle share of a faculty day {100 * (mean(idle_ratios) if idle_ratios else 0):.0f}%",
        }
    )

    # 3. Student idle time: gaps inside each class day.
    by_class_day: Dict[tuple, List[Any]] = {}
    for s in sessions:
        by_class_day.setdefault((s.class_id, s.day), []).append(s)
    gaps, slots = 0, 0
    for (cid, day), items in by_class_day.items():
        periods = sorted({i.period for i in items if i.period is not None})
        if periods:
            gaps += (periods[-1] - periods[0] + 1) - len(periods)
            slots += periods[-1] - periods[0] + 1
    factors.append(
        {
            "name": "student_idle_time",
            "value": round(1 - (gaps / slots if slots else 0), 3),
            "detail": f"{gaps} free period(s) sandwiched inside class days",
        }
    )

    # 4. Subject distribution: repeats of a theory subject on one day.
    repeats, theory = 0, 0
    counts: Dict[tuple, int] = {}
    for s in sessions:
        if s.is_lab:
            continue
        theory += 1
        k = (s.class_id, s.subject_id or s.subject, s.day)
        counts[k] = counts.get(k, 0) + 1
    repeats = sum(c - 1 for c in counts.values() if c > 1)
    factors.append(
        {
            "name": "subject_distribution",
            "value": round(1 - (repeats / theory if theory else 0), 3),
            "detail": f"{repeats} same-day repetition(s) of theory subjects",
        }
    )

    total_events = sum(len(v) for v in fac_events.values()) or 1
    factors.append(
        {
            "name": "consecutive_teaching",
            "value": round(max(0.0, 1 - long_runs / total_events * 4), 3),
            "detail": f"{long_runs} faculty period(s) beyond 3 back-to-back sessions",
        }
    )

    # 6. Room stability for theory: room changes between consecutive periods.
    changes, transitions = 0, 0
    for (cid, day), items in by_class_day.items():
        items = sorted((i for i in items if not i.is_lab and i.room_id), key=lambda x: x.start)
        for a, b in zip(items, items[1:]):
            transitions += 1
            if a.room_id != b.room_id:
                changes += 1
    factors.append(
        {
            "name": "room_stability",
            "value": round(1 - (changes / transitions if transitions else 0), 3),
            "detail": f"{changes} room change(s) between consecutive theory periods",
        }
    )

    spread = (max(edge_shares) - min(edge_shares)) if len(edge_shares) > 1 else 0.0
    factors.append(
        {
            "name": "first_last_fairness",
            "value": round(1 - spread, 3),
            "detail": f"share of first/last periods ranges {min(edge_shares or [0]):.0%}–{max(edge_shares or [0]):.0%} across faculty",
        }
    )

    total_w = sum(weights.get(f["name"], 0) for f in factors) or 1
    for f in factors:
        f["weight"] = weights.get(f["name"], 0)
        f["contribution"] = round(100 * f["weight"] * f["value"] / total_w, 2)
    score = round(sum(f["contribution"] for f in factors), 1)
    return {
        "score": score,
        "rating": _rating(score),
        "explanation": "Weighted sum of normalised factors (each 0–1). Higher is better; "
        "this is a quality estimate, not a proof of optimality.",
        "weights": weights,
        "factors": factors,
    }
