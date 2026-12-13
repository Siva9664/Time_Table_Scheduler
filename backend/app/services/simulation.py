"""Synthetic academic dataset generator (reproducible, seed-driven).

Used by the scenario tests, metamorphic tests and performance benchmarks. It
writes ordinary documents into a (test) MongoDB database through the same
field names the API uses — it never touches production data by itself; the
caller chooses the database.
"""

import random
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence

from bson import ObjectId

DAYS5 = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"]
DAYS6 = DAYS5 + ["Saturday"]


class DatasetBuilder:
    def __init__(self, db, seed: int = 0):
        self.db = db
        self.rng = random.Random(seed)

    def _insert(self, coll: str, doc: Dict[str, Any]) -> str:
        doc.setdefault("created_at", datetime.utcnow())
        return str(self.db[coll].insert_one(doc).inserted_id)

    def department(self, name: str, code: Optional[str] = None) -> str:
        return self._insert("departments", {"name": name, "code": code or name.upper()[:6]})

    def batch(
        self,
        name: str = "Day",
        start: str = "09:00",
        end: str = "16:00",
        period: int = 60,
        lunch: Optional[Sequence[str]] = ("12:00", "13:00"),
        breaks: Optional[List[Dict[str, str]]] = None,
    ) -> str:
        return self._insert(
            "batches",
            {
                "name": name,
                "start_time": start,
                "end_time": end,
                "period_duration": period,
                "break_times": breaks or [],
                "lunch_break": {"start": lunch[0], "end": lunch[1]} if lunch else {},
            },
        )

    def room(self, name: str, capacity: Optional[int] = 70, room_type: str = "lecture", department_id: Optional[str] = None) -> str:
        return self._insert(
            "rooms",
            {"name": name, "code": name, "capacity": capacity, "room_type": room_type, "department_id": department_id},
        )

    def faculty(
        self,
        name: str,
        department_id: Optional[str] = None,
        max_hours: int = 18,
        qualified: Optional[List[str]] = None,
        allocation_mode: str = "department",
        eligible_department_ids: Optional[List[str]] = None,
        **extra: Any,
    ) -> str:
        doc = {
            "name": name,
            "email": f"{name.lower().replace(' ', '.').replace('..', '.')}.{ObjectId()}@example.edu",
            "department_id": department_id,
            "max_hours_per_week": max_hours,
            "unavailable_slots": [],
            "allocation_mode": allocation_mode,
            "eligible_department_ids": eligible_department_ids or [],
            "qualified_subject_codes": qualified or [],
        }
        doc.update(extra)
        return self._insert("faculty", doc)

    def klass(
        self,
        name: str,
        department_id: str,
        batch_id: Optional[str],
        section: str = "A",
        students: int = 60,
        room_id: Optional[str] = None,
        semester: int = 3,
    ) -> str:
        return self._insert(
            "classes",
            {
                "name": name,
                "section": section,
                "semester": semester,
                "student_count": students,
                "department_id": department_id,
                "batch_id": batch_id,
                "room_id": room_id,
            },
        )

    def subject(
        self,
        class_id: str,
        name: str,
        code: str,
        hours: int,
        faculty_id: Optional[str] = None,
        requires_lab: bool = False,
        credits: Optional[int] = None,
    ) -> str:
        return self._insert(
            "subjects",
            {
                "name": name,
                "code": code,
                "hours_per_week": hours,
                "credits": credits if credits is not None else hours,
                "requires_lab": requires_lab,
                "class_id": class_id,
                "faculty_id": faculty_id,
            },
        )

    def combined_group(self, name: str, subject_ids: List[str], approved: bool = True) -> str:
        return self._insert("combined_groups", {"name": name, "subject_ids": subject_ids, "approved": approved})


def generate_institution(
    db,
    *,
    departments: int = 5,
    classes_per_department: int = 2,
    subjects_per_class: int = 5,
    hours_per_subject: int = 4,
    faculty_per_department: int = 6,
    lab_every: int = 0,
    seed: int = 7,
    days: Sequence[str] = DAYS5,
    common_math_faculty: int = 0,
    math_hours: int = 4,
) -> Dict[str, Any]:
    """A multi-department institution with realistic shared structure.

    Every department gets its own faculty qualified for its own subject codes
    (department mode). Optionally a pool of *common* mathematics faculty
    teaches MA101 to every class.
    """
    b = DatasetBuilder(db, seed)
    batch = b.batch("Day", "09:00", "17:00", 60, ("12:00", "13:00"))
    ids: Dict[str, Any] = {"departments": [], "classes": [], "faculty": [], "subjects": [], "batch": batch}
    b.room("LAB-1", 70, "lab")
    b.room("LAB-2", 70, "lab")
    math_fac = [
        b.faculty(f"Math Faculty {i + 1}", None, max_hours=18, qualified=["MA101"], allocation_mode="common")
        for i in range(common_math_faculty)
    ]
    ids["faculty"].extend(math_fac)
    for d in range(departments):
        dept = b.department(f"Dept {d + 1}", f"D{d + 1}")
        ids["departments"].append(dept)
        codes = [f"D{d + 1}S{k + 1}" for k in range(subjects_per_class)]
        facs = []
        for f in range(faculty_per_department):
            qual = [codes[f % len(codes)], codes[(f + 1) % len(codes)]]
            facs.append(b.faculty(f"D{d + 1} Faculty {f + 1}", dept, max_hours=18, qualified=qual))
        ids["faculty"].extend(facs)
        for c in range(classes_per_department):
            room = b.room(f"D{d + 1}-R{c + 1}", 70, "lecture", dept)
            cls = b.klass(f"Dept{d + 1} Y2", dept, batch, chr(ord("A") + c), 60, room)
            ids["classes"].append(cls)
            for k, code in enumerate(codes):
                lab = bool(lab_every) and (k % lab_every == lab_every - 1)
                ids["subjects"].append(
                    b.subject(cls, f"Subject {code}", code, 2 if lab else hours_per_subject, None, lab)
                )
            if common_math_faculty:
                ids["subjects"].append(b.subject(cls, "Mathematics", "MA101", math_hours))
    return ids
