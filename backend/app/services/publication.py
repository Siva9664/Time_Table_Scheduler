"""Timetable lifecycle: draft → published → archived, with version history.

Publication is the only operation that turns a timetable into a binding
commitment for faculty and rooms. It is:

* validated — the independent validator must report zero errors, including
  conflicts with every other published timetable of the same term;
* atomic with respect to other publications — a short-lived lock document in
  ``timetable_locks`` serialises concurrent publishers per tenant database,
  so two administrators cannot publish conflicting timetables at once;
* non-destructive — the previously published timetable of the same classes is
  never overwritten; it is marked superseded for those classes and archived
  once none of its classes remain current.
"""

import time
import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, Optional

from bson import ObjectId
from pymongo.errors import DuplicateKeyError

from .academic_policy import SchedulingPolicy
from .resource_calendar import term_key_for, timetable_class_ids, timetable_status
from .validation import validate_timetable

LOCK_ID = "publish"
LOCK_TTL_SECONDS = 120


class PublicationError(Exception):
    def __init__(self, message: str, report: Optional[Dict[str, Any]] = None, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.report = report
        self.status_code = status_code


def _oid(value):
    return ObjectId(value) if ObjectId.is_valid(str(value)) else value


def acquire_lock(db, owner: str, wait_seconds: float = 5.0) -> bool:
    deadline = time.time() + wait_seconds
    while True:
        now = datetime.utcnow()
        try:
            db["timetable_locks"].insert_one(
                {"_id": LOCK_ID, "owner": owner, "expires_at": now + timedelta(seconds=LOCK_TTL_SECONDS)}
            )
            return True
        except DuplicateKeyError:
            # Steal only an expired lock (crashed publisher).
            db["timetable_locks"].delete_one({"_id": LOCK_ID, "expires_at": {"$lt": now}})
        if time.time() >= deadline:
            return False
        time.sleep(0.05)


def release_lock(db, owner: str):
    db["timetable_locks"].delete_one({"_id": LOCK_ID, "owner": owner})


def term_key_of(doc: Dict[str, Any]) -> str:
    return doc.get("term_key") or term_key_for(doc.get("academic_year"), doc.get("semester"), doc.get("term"))


def publish_timetable(
    db,
    timetable_id: str,
    *,
    user: Optional[str] = None,
    policy: Optional[SchedulingPolicy] = None,
) -> Dict[str, Any]:
    owner = uuid.uuid4().hex
    if not acquire_lock(db, owner):
        raise PublicationError(
            "Another timetable is being published right now. Try again in a moment.", status_code=409
        )
    try:
        doc = db["timetables"].find_one({"_id": _oid(timetable_id)})
        if not doc:
            raise PublicationError("Timetable not found", status_code=404)
        status = timetable_status(doc)
        if status == "published":
            return {"status": "published", "id": str(doc["_id"]), "already_published": True}
        if status == "archived":
            raise PublicationError(
                "Archived timetables cannot be published directly. Restore it as a new draft first."
            )
        if not doc.get("schedule_data"):
            raise PublicationError("This timetable has no schedule to publish.")
        if str(doc.get("solver_status", "")).upper() == "PARTIAL":
            raise PublicationError("A partial timetable (missing contact hours) can never be published.")

        policy = policy or SchedulingPolicy.from_dict((doc.get("constraints_used") or {}).get("policy"))
        term_key = term_key_of(doc)
        report = validate_timetable(
            db,
            doc["schedule_data"],
            timetable_id=str(doc["_id"]),
            term_key=term_key,
            policy=policy,
            check_commitments=True,
            commitment_source="published",
        )
        if not report["valid"]:
            db["timetables"].update_one(
                {"_id": doc["_id"]},
                {"$set": {"validation": report, "validated_at": datetime.utcnow()}},
            )
            raise PublicationError(
                f"Timetable has {report['errors']} blocking violation(s) and cannot be published.",
                report=report,
            )

        classes = timetable_class_ids(doc)
        now = datetime.utcnow()
        superseded = []
        for other in db["timetables"].find({"status": "published"}):
            if other["_id"] == doc["_id"] or term_key_of(other) != term_key:
                continue
            overlap = classes & timetable_class_ids(other)
            if not overlap:
                continue
            already = {str(c) for c in other.get("superseded_class_ids") or []}
            remaining = timetable_class_ids(other) - already - overlap
            update: Dict[str, Any] = {"$addToSet": {"superseded_class_ids": {"$each": sorted(overlap)}}}
            if not remaining:
                update["$set"] = {"status": "archived", "archived_at": now, "superseded_by": str(doc["_id"])}
            db["timetables"].update_one({"_id": other["_id"]}, update)
            superseded.append({"id": str(other["_id"]), "name": other.get("name"), "classes": sorted(overlap), "archived": not remaining})

        db["timetables"].update_one(
            {"_id": doc["_id"]},
            {
                "$set": {
                    "status": "published",
                    "published_at": now,
                    "published_by": user,
                    "term_key": term_key,
                    "validation": report,
                    "validated_at": now,
                }
            },
        )
        return {"status": "published", "id": str(doc["_id"]), "superseded": superseded, "validation": report}
    finally:
        release_lock(db, owner)


def archive_timetable(db, timetable_id: str) -> Dict[str, Any]:
    res = db["timetables"].update_one(
        {"_id": _oid(timetable_id)},
        {"$set": {"status": "archived", "archived_at": datetime.utcnow()}},
    )
    if res.matched_count == 0:
        raise PublicationError("Timetable not found", status_code=404)
    return {"status": "archived", "id": timetable_id}


def restore_as_draft(db, timetable_id: str, user: Optional[str] = None) -> str:
    """Create a new draft from any historical version (never mutates history)."""
    doc = db["timetables"].find_one({"_id": _oid(timetable_id)})
    if not doc:
        raise PublicationError("Timetable not found", status_code=404)
    copy = {k: v for k, v in doc.items() if k not in {"_id", "status", "published_at", "archived_at", "superseded_class_ids", "superseded_by", "validation"}}
    copy.update(
        {
            "name": f"{doc.get('name', 'Timetable')} (restored)",
            "status": "draft",
            "parent_id": str(doc["_id"]),
            "restored_from": str(doc["_id"]),
            "created_at": datetime.utcnow(),
            "created_by": user,
            "version": int(doc.get("version") or 1) + 1,
        }
    )
    return str(db["timetables"].insert_one(copy).inserted_id)


def diff_timetables(old: Dict[str, Any], new: Dict[str, Any]) -> Dict[str, Any]:
    """Session-level comparison of two schedules (by class, day and time)."""

    def index(schedule):
        out = {}
        for key, cls in (schedule or {}).items():
            if not isinstance(cls, dict):
                continue
            cid = str(cls.get("class_id") or key)
            for day, slots in (cls.get("timetable") or {}).items():
                for slot in slots or []:
                    if not isinstance(slot, dict) or slot.get("slot_type") == "break":
                        continue
                    k = (cid, day, slot.get("start_min", slot.get("time")), slot.get("period"))
                    out[k] = {
                        "class": cls.get("class_name"),
                        "day": day,
                        "time": slot.get("time"),
                        "subject": slot.get("subject"),
                        "faculty": slot.get("faculty"),
                        "faculty_id": slot.get("faculty_id"),
                        "room": slot.get("room"),
                    }
        return out

    a, b = index(old), index(new)
    changed, affected_faculty, affected_classes = [], set(), set()
    for k in sorted(set(a) | set(b), key=lambda x: tuple(str(i) for i in x)):
        before, after = a.get(k), b.get(k)
        if (before or {}).get("subject") == (after or {}).get("subject") and (before or {}).get(
            "faculty_id"
        ) == (after or {}).get("faculty_id") and (before or {}).get("room") == (after or {}).get("room"):
            continue
        reasons = []
        if (before or {}).get("subject") != (after or {}).get("subject"):
            reasons.append("subject changed")
        if (before or {}).get("faculty_id") != (after or {}).get("faculty_id"):
            reasons.append("faculty changed")
        if (before or {}).get("room") != (after or {}).get("room"):
            reasons.append("room changed")
        ref = after or before
        changed.append({"class": ref["class"], "day": ref["day"], "time": ref["time"], "before": before, "after": after, "reasons": reasons})
        for side in (before, after):
            if side and side.get("faculty"):
                affected_faculty.add(side["faculty"])
        affected_classes.add(ref["class"])
    total = max(1, len([1 for x in a.values() if x.get("subject")]))
    return {
        "changed_sessions": changed,
        "changed_count": len(changed),
        "stability": round(1 - min(1.0, len(changed) / total), 3),
        "affected_faculty": sorted(affected_faculty),
        "affected_classes": sorted(c for c in affected_classes if c),
    }
