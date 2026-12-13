"""End-to-end timetable generation pipeline used by the API.

load → feasibility → qualified assignment → CP-SAT → extraction →
independent validation → quality scoring → save as DRAFT.

A generation never overwrites or publishes anything: the result is always a
new draft with its own version number. Invalid or incomplete results are not
saved at all.
"""

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from bson import ObjectId

from .academic_policy import SchedulingPolicy
from .publication import diff_timetables
from .quality import score_timetable
from .resource_calendar import term_key_for
from .scheduler import TimetableScheduler
from .validation import validate_timetable

logger = logging.getLogger(__name__)


class GenerationError(Exception):
    def __init__(self, status_code: int, detail: Dict[str, Any]):
        super().__init__(detail.get("message"))
        self.status_code = status_code
        self.detail = detail


def _oid(v):
    return ObjectId(v) if ObjectId.is_valid(str(v)) else v


def build_scheduler(db, request, custom_constraints: List[Dict[str, Any]], time_limit: int) -> TimetableScheduler:
    policy = SchedulingPolicy.from_dict(getattr(request, "policy", None))
    term_key = term_key_for(request.academic_year, request.semester, getattr(request, "term", None))
    base_schedule, exclude = None, []
    base_id = getattr(request, "base_timetable_id", None)
    if base_id:
        base = db["timetables"].find_one({"_id": _oid(base_id)})
        if not base:
            raise GenerationError(404, {"message": "Base timetable not found"})
        base_schedule = base.get("schedule_data") or {}
        exclude = [str(base["_id"])]
    return TimetableScheduler(
        db=db,
        working_days=request.working_days,
        periods_per_day=request.periods_per_day,
        time_limit_seconds=int(getattr(request, "time_limit_seconds", None) or time_limit),
        custom_constraints=custom_constraints,
        policy=policy,
        term_key=term_key,
        base_schedule=base_schedule,
        locked_sessions=getattr(request, "locked_sessions", None) or [],
        exclude_timetable_ids=exclude,
        use_global_commitments=getattr(request, "use_global_commitments", True),
    )


def feasibility_only(db, request) -> Dict[str, Any]:
    from .feasibility import analyze_feasibility

    sched = build_scheduler(db, request, [], 10)
    summary = sched.load_data(request.department_ids, request.batch_ids, request.class_ids, request.faculty_ids)
    sched._sync_periods_per_day_to_batch_timings()
    if not sched.classes or not sched.subjects:
        return {
            "status": "invalid_input",
            "headline": "No classes with mapped subjects were found for this selection.",
            "issues": [],
            "metrics": summary,
            "faculty_demand": [],
            "subject_pools": [],
        }
    report = analyze_feasibility(sched)
    report["data_summary"] = summary
    report["commitment_sources"] = sched.calendar.source_timetables
    return report


def run_generation(
    db,
    request,
    custom_constraints: List[Dict[str, Any]],
    parse_diagnostics: Dict[str, Any],
    time_limit: int,
    user: Optional[str] = None,
) -> Dict[str, Any]:
    sched = build_scheduler(db, request, custom_constraints, time_limit)
    result = sched.generate_schedule(
        department_ids=request.department_ids,
        batch_ids=request.batch_ids,
        class_ids=request.class_ids,
        faculty_ids=request.faculty_ids,
    )
    status = result.get("status")
    common = {
        "status": status,
        "message": result.get("message"),
        "feasibility": result.get("feasibility"),
        "blocked_by_commitments": result.get("blocked_by_commitments", []),
        "auto_assign_failures": result.get("auto_assign_failures", []),
        "constraint_warnings": result.get("constraint_warnings", []),
    }
    if status == "ERROR":
        raise GenerationError(400, {**common, "message": result.get("message") or "Invalid input"})
    if status in ("INFEASIBLE", "MODEL_INVALID"):
        raise GenerationError(
            400,
            {**common, "message": result.get("message") or f"Could not find valid timetable. Status: {status}"},
        )
    if status == "UNKNOWN" or not result.get("schedule"):
        raise GenerationError(
            408 if status == "UNKNOWN" else 400,
            {**common, "message": result.get("message") or "Solver returned no timetable"},
        )

    term_key = sched.term_key
    validation = validate_timetable(
        db,
        result["schedule"],
        term_key=term_key,
        policy=sched.policy,
        check_commitments=sched.use_global_commitments,
        commitment_source=sched.policy.commitment_source,
    )
    if status == "PARTIAL" and not sched.policy.allow_partial_schedule:
        raise GenerationError(400, {**common, "message": "Generated timetable is missing contact hours."})
    if not validation["valid"] and status != "PARTIAL":
        # Defence in depth: the solver claimed success but the independent
        # validator disagrees. Never save such a timetable as valid.
        logger.error("Validator rejected solver output: %s", validation["violations"][:5])
        raise GenerationError(
            500,
            {
                **common,
                "message": "Internal consistency check failed: the generated timetable violates "
                "mandatory rules and was not saved.",
                "validation": validation,
            },
        )
    quality = score_timetable(result["schedule"], validation)

    parent_id, version, comparison = None, 1, None
    base_id = getattr(request, "base_timetable_id", None)
    if base_id:
        base = db["timetables"].find_one({"_id": _oid(base_id)})
        if base:
            parent_id = str(base["_id"])
            version = int(base.get("version") or 1) + 1
            comparison = diff_timetables(base.get("schedule_data"), result["schedule"])
            comparison["quality_before"] = (base.get("quality") or {}).get("score")
            comparison["quality_after"] = quality.get("score")

    doc = {
        "name": request.name,
        "academic_year": request.academic_year,
        "semester": request.semester,
        "term": getattr(request, "term", None),
        "term_key": term_key,
        "status": "draft",
        "version": version,
        "parent_id": parent_id,
        "created_by": user,
        "schedule_data": result["schedule"],
        "constraints_used": {
            "working_days": request.working_days,
            "periods_per_day": result.get("effective_periods_per_day", request.periods_per_day),
            "requested_periods_per_day": request.periods_per_day,
            "department_ids": request.department_ids,
            "batch_ids": request.batch_ids,
            "class_ids": request.class_ids,
            "start_time": request.start_time,
            "end_time": request.end_time,
            "period_duration_mins": request.period_duration_mins,
            "break_after_period": request.break_after_period,
            "break_duration_mins": request.break_duration_mins,
            "lunch_after_period": request.lunch_after_period,
            "lunch_duration_mins": request.lunch_duration_mins,
            "break2_after_period": request.break2_after_period,
            "break2_duration_mins": request.break2_duration_mins,
            "constraints_text": request.constraints_text,
            "custom_constraints": custom_constraints,
            "parse_diagnostics": parse_diagnostics,
            "auto_adjustments": result.get("auto_adjustments", []),
            "constraint_warnings": result.get("constraint_warnings", []),
            "substitutes": result.get("substitutes", {}),
            "auto_assigned_subjects": (result.get("data_summary") or {}).get("auto_assigned_subjects", []),
            "blocked_by_commitments": result.get("blocked_by_commitments", []),
            "commitment_sources": result.get("commitment_sources", []),
            "lock_conflicts": result.get("lock_conflicts", []),
            "policy": sched.policy.to_dict(),
            "proven_optimal": bool(result.get("proven_optimal")),
            "comparison": comparison,
        },
        "solver_status": status,
        "solve_time_seconds": result.get("solve_time", 0.0),
        "validation": validation,
        "validated_at": datetime.utcnow(),
        "quality": quality,
        "feasibility": result.get("feasibility"),
        "created_at": datetime.utcnow(),
    }
    ins = db["timetables"].insert_one(doc)
    return db["timetables"].find_one({"_id": ins.inserted_id})
