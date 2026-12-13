"""Scheduling intelligence endpoints: feasibility, validation, publication,
version history, comparison, combined groups, substitutions and analytics."""

from datetime import datetime
from typing import Any, Dict, List, Optional

from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException
from pymongo.database import Database

from ...core.security import get_admin_user, get_current_user, get_tenant_db
from ...models.timetable import timetable_helper
from ...schemas.timetable import (
    CombinedGroupBase,
    CombinedGroupResponse,
    SubstitutionCreate,
    SubstitutionSuggestRequest,
    TimetableGenerateRequest,
    TimetableResponse,
)
from ...services.academic_policy import SchedulingPolicy
from ...services.faculty_eligibility import EligibilityIndex, allocation_mode
from ...services.generation_service import GenerationError, feasibility_only
from ...services.publication import (
    PublicationError,
    archive_timetable,
    diff_timetables,
    publish_timetable,
    restore_as_draft,
    term_key_of,
)
from ...services.quality import score_timetable
from ...services.resource_calendar import build_calendar, timetable_status
from ...services.substitution import decide_substitution, propose_substitution, suggest_substitutes
from ...services.validation import validate_timetable

router = APIRouter(redirect_slashes=False)


def _oid(value: str):
    if not ObjectId.is_valid(value):
        raise HTTPException(status_code=422, detail=f"Invalid id: {value}")
    return ObjectId(value)


def _timetable(db: Database, id: str) -> Dict[str, Any]:
    doc = db["timetables"].find_one({"_id": _oid(id)})
    if not doc:
        raise HTTPException(status_code=404, detail="Timetable not found")
    return doc


def _policy_of(doc: Dict[str, Any]) -> SchedulingPolicy:
    return SchedulingPolicy.from_dict((doc.get("constraints_used") or {}).get("policy"))


# ── Feasibility ─────────────────────────────────────────────────────────────
@router.post("/feasibility")
def check_feasibility(
    request: TimetableGenerateRequest,
    db: Database = Depends(get_tenant_db),
    current_user: dict = Depends(get_admin_user),
):
    """Pre-generation resource demand & feasibility report (no solving)."""
    try:
        return feasibility_only(db, request)
    except GenerationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail)


@router.get("/scheduling/policy")
def default_policy(current_user: dict = Depends(get_current_user)):
    return SchedulingPolicy().to_dict()


# ── Validation, quality, lifecycle ─────────────────────────────────────────
@router.post("/timetables/{id}/validate")
def validate(id: str, db: Database = Depends(get_tenant_db), current_user: dict = Depends(get_current_user)):
    doc = _timetable(db, id)
    report = validate_timetable(
        db,
        doc.get("schedule_data") or {},
        timetable_id=id,
        term_key=term_key_of(doc),
        policy=_policy_of(doc),
    )
    quality = score_timetable(doc.get("schedule_data") or {}, report)
    db["timetables"].update_one(
        {"_id": doc["_id"]},
        {"$set": {"validation": report, "quality": quality, "validated_at": datetime.utcnow()}},
    )
    return {"validation": report, "quality": quality}


@router.get("/timetables/{id}/quality")
def quality(id: str, db: Database = Depends(get_tenant_db), current_user: dict = Depends(get_current_user)):
    doc = _timetable(db, id)
    return doc.get("quality") or score_timetable(doc.get("schedule_data") or {}, doc.get("validation"))


@router.post("/timetables/{id}/publish")
def publish(id: str, db: Database = Depends(get_tenant_db), current_user: dict = Depends(get_admin_user)):
    try:
        return publish_timetable(db, id, user=current_user.get("username"))
    except PublicationError as exc:
        raise HTTPException(status_code=exc.status_code, detail={"message": exc.message, "validation": exc.report})


@router.post("/timetables/{id}/archive")
def archive(id: str, db: Database = Depends(get_tenant_db), current_user: dict = Depends(get_admin_user)):
    try:
        return archive_timetable(db, id)
    except PublicationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message)


@router.post("/timetables/{id}/restore", response_model=TimetableResponse)
def restore(id: str, db: Database = Depends(get_tenant_db), current_user: dict = Depends(get_admin_user)):
    try:
        new_id = restore_as_draft(db, id, user=current_user.get("username"))
    except PublicationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message)
    return timetable_helper(db["timetables"].find_one({"_id": ObjectId(new_id)}))


@router.get("/timetables/{id}/history")
def history(id: str, db: Database = Depends(get_tenant_db), current_user: dict = Depends(get_current_user)):
    """Ancestors and descendants of a timetable (version chain)."""
    docs = list(db["timetables"].find({}, {"schedule_data": 0}))
    by_id = {str(d["_id"]): d for d in docs}
    if id not in by_id:
        raise HTTPException(status_code=404, detail="Timetable not found")
    chain, cur = [], by_id[id]
    while cur is not None:
        chain.append(cur)
        cur = by_id.get(cur.get("parent_id")) if cur.get("parent_id") else None
    children = [d for d in docs if d.get("parent_id") == id]

    def row(d):
        return {
            "id": str(d["_id"]),
            "name": d.get("name"),
            "status": timetable_status(d),
            "version": d.get("version") or 1,
            "created_at": d.get("created_at"),
            "published_at": d.get("published_at"),
            "quality": (d.get("quality") or {}).get("score"),
            "valid": (d.get("validation") or {}).get("valid"),
        }

    return {"lineage": [row(d) for d in chain], "children": [row(d) for d in children]}


@router.get("/timetables/{id}/compare/{other_id}")
def compare(id: str, other_id: str, db: Database = Depends(get_tenant_db), current_user: dict = Depends(get_current_user)):
    a, b = _timetable(db, id), _timetable(db, other_id)
    diff = diff_timetables(a.get("schedule_data"), b.get("schedule_data"))
    diff["quality_before"] = (a.get("quality") or {}).get("score")
    diff["quality_after"] = (b.get("quality") or {}).get("score")
    diff["quality_difference"] = (
        round(diff["quality_after"] - diff["quality_before"], 1)
        if diff["quality_after"] is not None and diff["quality_before"] is not None
        else None
    )
    return diff


# ── Combined teaching groups ───────────────────────────────────────────────
def _group_out(d):
    return {
        "id": str(d["_id"]),
        "name": d.get("name", ""),
        "subject_ids": [str(s) for s in d.get("subject_ids") or []],
        "approved": bool(d.get("approved")),
        "notes": d.get("notes"),
        "created_at": d.get("created_at") or datetime.utcnow(),
    }


def _check_group(db: Database, group: CombinedGroupBase):
    if len(set(group.subject_ids)) < 2:
        raise HTTPException(status_code=400, detail="A combined group needs at least two class subjects.")
    subs = [db["subjects"].find_one({"_id": _oid(s)}) for s in group.subject_ids]
    if any(s is None for s in subs):
        raise HTTPException(status_code=404, detail="One or more subjects were not found.")
    problems = []
    if any(not s.get("class_id") for s in subs):
        problems.append("every member must be a subject mapped to a class")
    if len({s.get("class_id") for s in subs}) != len(subs):
        problems.append("members must belong to different classes")
    if len({bool(s.get("requires_lab")) for s in subs}) > 1:
        problems.append("theory and lab sessions cannot be combined")
    fac = {str(s.get("faculty_id")) for s in subs if s.get("faculty_id")}
    if len(fac) > 1:
        problems.append("members are assigned to different faculty; a combined lecture has one teacher")
    if problems:
        raise HTTPException(status_code=400, detail="Invalid combined group: " + "; ".join(problems))


@router.get("/combined-groups", response_model=List[CombinedGroupResponse])
def list_groups(db: Database = Depends(get_tenant_db), current_user: dict = Depends(get_current_user)):
    return [_group_out(d) for d in db["combined_groups"].find()]


@router.post("/combined-groups", response_model=CombinedGroupResponse)
def create_group(group: CombinedGroupBase, db: Database = Depends(get_tenant_db), current_user: dict = Depends(get_admin_user)):
    _check_group(db, group)
    doc = {**group.dict(), "created_at": datetime.utcnow(), "created_by": current_user.get("username")}
    if group.approved:
        doc["approved_by"] = current_user.get("username")
        doc["approved_at"] = datetime.utcnow()
    res = db["combined_groups"].insert_one(doc)
    return _group_out(db["combined_groups"].find_one({"_id": res.inserted_id}))


@router.put("/combined-groups/{id}", response_model=CombinedGroupResponse)
def update_group(id: str, group: CombinedGroupBase, db: Database = Depends(get_tenant_db), current_user: dict = Depends(get_admin_user)):
    _check_group(db, group)
    update = {**group.dict(), "updated_at": datetime.utcnow()}
    if group.approved:
        update["approved_by"] = current_user.get("username")
        update["approved_at"] = datetime.utcnow()
    res = db["combined_groups"].update_one({"_id": _oid(id)}, {"$set": update})
    if res.matched_count == 0:
        raise HTTPException(status_code=404, detail="Not found")
    return _group_out(db["combined_groups"].find_one({"_id": _oid(id)}))


@router.delete("/combined-groups/{id}")
def delete_group(id: str, db: Database = Depends(get_tenant_db), current_user: dict = Depends(get_admin_user)):
    if db["combined_groups"].delete_one({"_id": _oid(id)}).deleted_count == 0:
        raise HTTPException(status_code=404, detail="Not found")
    return {"message": "Deleted"}


# ── Substitutions ──────────────────────────────────────────────────────────
@router.post("/substitutions/suggest")
def suggest(req: SubstitutionSuggestRequest, db: Database = Depends(get_tenant_db), current_user: dict = Depends(get_admin_user)):
    try:
        return suggest_substitutes(
            db, req.faculty_id, date=req.date, day=req.day, start_min=req.start_min, end_min=req.end_min, term_key=req.term_key
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/substitutions")
def list_substitutions(
    date: Optional[str] = None, db: Database = Depends(get_tenant_db), current_user: dict = Depends(get_current_user)
):
    query = {"date": date} if date else {}
    out = []
    for d in db["substitutions"].find(query).sort("created_at", -1):
        d["id"] = str(d.pop("_id"))
        out.append(d)
    return out


@router.post("/substitutions")
def create_substitution(req: SubstitutionCreate, db: Database = Depends(get_tenant_db), current_user: dict = Depends(get_admin_user)):
    try:
        return {"id": propose_substitution(db, req.dict(), user=current_user.get("username")), "status": "proposed"}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/substitutions/{id}/approve")
def approve_substitution(id: str, db: Database = Depends(get_tenant_db), current_user: dict = Depends(get_admin_user)):
    try:
        return decide_substitution(db, id, True, user=current_user.get("username"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/substitutions/{id}/reject")
def reject_substitution(id: str, db: Database = Depends(get_tenant_db), current_user: dict = Depends(get_admin_user)):
    try:
        return decide_substitution(db, id, False, user=current_user.get("username"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# ── Analytics ──────────────────────────────────────────────────────────────
@router.get("/analytics/faculty-matrix")
def faculty_matrix(
    term_key: Optional[str] = None,
    include_drafts: bool = False,
    db: Database = Depends(get_tenant_db),
    current_user: dict = Depends(get_current_user),
):
    """Global faculty availability/workload matrix across ALL departments."""
    cal = build_calendar(db, term_key, source="published_and_drafts" if include_drafts else "published")
    departments = {str(d["_id"]): d.get("name", "") for d in db["departments"].find()}
    rows = []
    for f in db["faculty"].find():
        fid = str(f["_id"])
        sessions = cal.faculty_busy.get(fid, [])
        events = {}
        for s in sessions:
            events.setdefault(s.event_key, s)
        by_day: Dict[str, List[Dict[str, Any]]] = {}
        for s in sorted(events.values(), key=lambda x: (x.day, x.start)):
            by_day.setdefault(s.day, []).append(
                {"start": s.start, "end": s.end, "subject": s.subject, "class": s.class_name, "room": s.room}
            )
        max_h = f.get("max_hours_per_week")
        max_h = int(max_h) if max_h is not None else SchedulingPolicy().default_faculty_max_hours_per_week
        mode = allocation_mode(f)
        rows.append(
            {
                "faculty_id": fid,
                "name": f.get("name"),
                "home_department": departments.get(str(f.get("department_id")), ""),
                "allocation_mode": mode,
                "eligible_departments": "All"
                if mode == "common"
                else [departments.get(str(d), str(d)) for d in [f.get("department_id")] + list(f.get("eligible_department_ids") or []) if d],
                "qualified_subject_codes": f.get("qualified_subject_codes") or [],
                "teaching_periods": len(events),
                "max_hours_per_week": max_h,
                "utilisation": round(len(events) / max_h, 3) if max_h else None,
                "departments_served": sorted({departments.get(str((db["classes"].find_one({"_id": ObjectId(s.class_id)}) or {}).get("department_id")), "") for s in events.values() if ObjectId.is_valid(s.class_id)} - {""}),
                "unavailable_slots": f.get("unavailable_slots") or [],
                "available_days": f.get("available_days") or [],
                "schedule": by_day,
            }
        )
    rows.sort(key=lambda r: -(r["utilisation"] or 0))
    return {"faculty": rows, "sources": cal.source_timetables}


@router.get("/analytics/room-utilisation")
def room_utilisation(
    term_key: Optional[str] = None, db: Database = Depends(get_tenant_db), current_user: dict = Depends(get_current_user)
):
    cal = build_calendar(db, term_key, source="published")
    out = []
    for r in db["rooms"].find():
        rid = str(r["_id"])
        events = {s.event_key: s for s in cal.room_busy.get(rid, [])}
        by_day: Dict[str, int] = {}
        for s in events.values():
            by_day[s.day] = by_day.get(s.day, 0) + 1
        out.append(
            {"room_id": rid, "name": r.get("name"), "room_type": r.get("room_type", "lecture"), "capacity": r.get("capacity"), "periods_used": len(events), "by_day": by_day}
        )
    out.sort(key=lambda x: -x["periods_used"])
    return {"rooms": out, "sources": cal.source_timetables}


@router.get("/analytics/data-completeness")
def data_completeness(db: Database = Depends(get_tenant_db), current_user: dict = Depends(get_current_user)):
    """Academic data completeness indicator with actionable gaps."""
    classes = list(db["classes"].find())
    subjects = list(db["subjects"].find({"class_id": {"$nin": [None, ""]}}))
    faculty = list(db["faculty"].find())
    rooms = list(db["rooms"].find())
    mapped = [s for s in subjects if s.get("faculty_id")]
    elig = EligibilityIndex(faculty, mapped)
    class_by_id = {str(c["_id"]): c for c in classes}
    gaps = []
    no_batch = [c for c in classes if not c.get("batch_id")]
    if no_batch:
        gaps.append({"severity": "warning", "message": f"{len(no_batch)} class(es) have no batch timings; a default 09:00 × 60-min grid is assumed."})
    no_size = [c for c in classes if not c.get("student_count")]
    if no_size:
        gaps.append({"severity": "warning", "message": f"{len(no_size)} class(es) have no student count; room capacity cannot be checked."})
    class_ids_with_subjects = {s.get("class_id") for s in subjects}
    empty = [c for c in classes if str(c["_id"]) not in class_ids_with_subjects]
    if empty:
        gaps.append({"severity": "info", "message": f"{len(empty)} class(es) have no subjects mapped."})
    unassigned = [s for s in subjects if not s.get("faculty_id")]
    no_candidate = [s for s in unassigned if not elig.eligible_candidates(s, class_by_id.get(str(s.get("class_id"))))]
    if no_candidate:
        gaps.append(
            {
                "severity": "error",
                "message": f"{len(no_candidate)} subject mapping(s) have no faculty and no qualified, authorised candidate: "
                + ", ".join(sorted({s.get('code') or s.get('name') for s in no_candidate})[:10]),
            }
        )
    no_qual = [f for f in faculty if not f.get("qualified_subject_codes") and not f.get("qualified_subject_ids")]
    if no_qual:
        gaps.append({"severity": "info", "message": f"{len(no_qual)} faculty have no recorded qualifications; they can only teach subjects explicitly mapped to them."})
    if any(s.get("requires_lab") for s in subjects) and not any(str(r.get("room_type")) == "lab" for r in rooms):
        gaps.append({"severity": "error", "message": "Lab subjects exist but no lab room is defined."})
    checks = 6
    penalty = sum({"error": 1.0, "warning": 0.5, "info": 0.2}[g["severity"]] for g in gaps)
    return {
        "score": max(0, round(100 * (1 - penalty / checks))),
        "counts": {
            "classes": len(classes),
            "subject_mappings": len(subjects),
            "faculty": len(faculty),
            "rooms": len(rooms),
            "unassigned_subjects": len(unassigned),
        },
        "gaps": gaps,
    }
