"""Global resource calendar.

Builds the set of *existing* commitments (faculty and room occupancy) from
saved timetables so that a new generation for one department respects what
other departments have already been given — even when those timetables were
generated in separate requests, use different period numbering, or different
start/end times. Overlap is always decided on real time intervals
(minutes from midnight on a named weekday), never on period numbers.
"""

import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

TIME_RANGE_RE = re.compile(
    r"^\s*(\d{1,2}):(\d{2})\s*([AaPp][Mm])?\s*-\s*(\d{1,2}):(\d{2})\s*([AaPp][Mm])?\s*$"
)

TIMETABLE_STATUSES = {"draft", "published", "archived"}


def _s(v: Any) -> str:
    return str(v) if v is not None else ""


def _to_minutes(h: str, m: str, ampm: Optional[str]) -> int:
    hour = int(h)
    if ampm:
        ampm = ampm.lower()
        if ampm == "pm" and hour != 12:
            hour += 12
        if ampm == "am" and hour == 12:
            hour = 0
    return hour * 60 + int(m)


def parse_time_range(text: Any) -> Optional[Tuple[int, int]]:
    """Parse '9:00 AM - 10:00 AM' or '09:00 - 10:00' into minutes."""
    match = TIME_RANGE_RE.match(_s(text))
    if not match:
        return None
    start = _to_minutes(match.group(1), match.group(2), match.group(3))
    end = _to_minutes(match.group(4), match.group(5), match.group(6) or match.group(3))
    if end <= start:
        return None
    return start, end


def intervals_overlap(a_start: int, a_end: int, b_start: int, b_end: int) -> bool:
    return a_start < b_end and b_start < a_end


def term_key_for(academic_year: Any, semester: Any, term: Any = None) -> str:
    """Timetables only compete for resources inside the same academic term.

    Odd semesters (1,3,5,7) run concurrently, as do even semesters. An explicit
    ``term`` label overrides the derived parity (e.g. "summer").
    """
    if term:
        return f"{_s(academic_year).strip()}|{_s(term).strip().lower()}"
    try:
        parity = "odd" if int(semester) % 2 == 1 else "even"
    except (TypeError, ValueError):
        parity = "any"
    return f"{_s(academic_year).strip()}|{parity}"


def timetable_status(doc: Dict[str, Any]) -> str:
    status = _s(doc.get("status")).lower()
    return status if status in TIMETABLE_STATUSES else "draft"


def timetable_class_ids(doc: Dict[str, Any]) -> Set[str]:
    ids = set()
    for key, cls in (doc.get("schedule_data") or {}).items():
        if isinstance(cls, dict) and cls.get("class_id"):
            ids.add(_s(cls["class_id"]))
        elif key.startswith("class_"):
            ids.add(key[len("class_"):])
    return ids


@dataclass
class Session:
    """One scheduled teaching event occurrence (may serve several classes)."""

    timetable_id: str
    day: str  # lower-case weekday name
    start: int
    end: int
    class_id: str
    class_name: str = ""
    subject_id: str = ""
    subject: str = ""
    subject_code: str = ""
    faculty_id: str = ""
    faculty: str = ""
    room_id: str = ""
    room: str = ""
    session_id: str = ""
    period: Optional[int] = None
    is_lab: bool = False
    combined_group_id: str = ""
    is_locked: bool = False
    extra: Dict[str, Any] = field(default_factory=dict)

    @property
    def event_key(self) -> str:
        """Identity of the *teaching event* (combined classes share one)."""
        if self.session_id:
            return f"{self.timetable_id}:{self.session_id}"
        return f"{self.timetable_id}:{self.class_id}:{self.day}:{self.start}"


def iter_sessions(
    doc: Dict[str, Any], faculty_name_index: Optional[Dict[str, str]] = None
) -> Iterable[Session]:
    """Yield teaching sessions from a saved timetable document.

    Legacy documents lack ``faculty_id``/``start_min``; those are recovered
    from the display time string and an exact (unique) faculty-name lookup.
    """
    tid = _s(doc.get("_id"))
    for key, cls in (doc.get("schedule_data") or {}).items():
        if not isinstance(cls, dict):
            continue
        class_id = _s(cls.get("class_id")) or (key[len("class_"):] if key.startswith("class_") else key)
        for day, slots in (cls.get("timetable") or {}).items():
            for slot in slots or []:
                if not isinstance(slot, dict) or slot.get("slot_type") == "break":
                    continue
                if not slot.get("subject"):
                    continue
                start, end = slot.get("start_min"), slot.get("end_min")
                if start is None or end is None:
                    parsed = parse_time_range(slot.get("time"))
                    if not parsed:
                        continue
                    start, end = parsed
                faculty_id = _s(slot.get("faculty_id"))
                if not faculty_id and faculty_name_index:
                    faculty_id = faculty_name_index.get(_s(slot.get("faculty")).strip().lower(), "")
                yield Session(
                    timetable_id=tid,
                    day=_s(day).lower(),
                    start=int(start),
                    end=int(end),
                    class_id=class_id,
                    class_name=_s(cls.get("class_name")),
                    subject_id=_s(slot.get("subject_id")),
                    subject=_s(slot.get("subject")),
                    subject_code=_s(slot.get("subject_code")),
                    faculty_id=faculty_id,
                    faculty=_s(slot.get("faculty")),
                    room_id=_s(slot.get("room_id")),
                    room=_s(slot.get("room")),
                    session_id=_s(slot.get("session_id")),
                    period=slot.get("period"),
                    is_lab=bool(slot.get("is_lab")),
                    combined_group_id=_s(slot.get("combined_group_id")),
                    is_locked=bool(slot.get("is_locked")),
                )


def faculty_name_index(faculty_docs: Iterable[Dict[str, Any]]) -> Dict[str, str]:
    """name(lower) -> id, only for names that are unique (identical names are ambiguous)."""
    counts: Dict[str, List[str]] = {}
    for f in faculty_docs:
        name = _s(f.get("name")).strip().lower()
        if name:
            counts.setdefault(name, []).append(_s(f.get("_id")))
    return {name: ids[0] for name, ids in counts.items() if len(ids) == 1}


class ResourceCalendar:
    """Faculty/room commitments that a generation or publication must respect."""

    def __init__(self):
        self.faculty_busy: Dict[str, List[Session]] = {}
        self.room_busy: Dict[str, List[Session]] = {}
        self.source_timetables: List[Dict[str, Any]] = []

    def add_session(self, s: Session):
        if s.faculty_id:
            self.faculty_busy.setdefault(s.faculty_id, []).append(s)
        if s.room_id:
            self.room_busy.setdefault(s.room_id, []).append(s)

    @staticmethod
    def _conflicts(entries: List[Session], day: str, start: int, end: int) -> List[Session]:
        day = day.lower()
        return [e for e in entries if e.day == day and intervals_overlap(start, end, e.start, e.end)]

    def faculty_conflicts(self, faculty_id: str, day: str, start: int, end: int) -> List[Session]:
        return self._conflicts(self.faculty_busy.get(_s(faculty_id), []), day, start, end)

    def room_conflicts(self, room_id: str, day: str, start: int, end: int) -> List[Session]:
        return self._conflicts(self.room_busy.get(_s(room_id), []), day, start, end)

    def faculty_committed_events(self, faculty_id: str, day: Optional[str] = None) -> int:
        """Distinct teaching events (combined sessions counted once)."""
        events = {
            s.event_key
            for s in self.faculty_busy.get(_s(faculty_id), [])
            if day is None or s.day == day.lower()
        }
        return len(events)

    def faculty_committed_minutes(self, faculty_id: str) -> int:
        seen = {}
        for s in self.faculty_busy.get(_s(faculty_id), []):
            seen[s.event_key] = s.end - s.start
        return sum(seen.values())


def build_calendar(
    db,
    term_key: Optional[str],
    exclude_class_ids: Iterable[str] = (),
    exclude_timetable_ids: Iterable[str] = (),
    source: str = "published",
) -> ResourceCalendar:
    """Collect commitments from other timetables in the same academic term.

    * Archived timetables never block.
    * Timetables covering a class that is being (re)generated are excluded —
      the new timetable will supersede them for that class on publication.
      If such a timetable *also* covers other classes, only the sessions of
      the classes not being regenerated are kept.
    * Drafts only block when ``source == "published_and_drafts"`` (newest
      draft per class).
    """
    calendar = ResourceCalendar()
    exclude_classes = {_s(c) for c in exclude_class_ids}
    exclude_tts = {_s(t) for t in exclude_timetable_ids}
    try:
        faculty_docs = list(db["faculty"].find({}, {"name": 1}))
    except Exception:
        faculty_docs = []
    name_index = faculty_name_index(faculty_docs)

    docs = list(db["timetables"].find({}))
    candidates = []
    for doc in docs:
        if _s(doc.get("_id")) in exclude_tts:
            continue
        status = timetable_status(doc)
        if status == "archived":
            continue
        if status == "draft" and source != "published_and_drafts":
            continue
        doc_term = doc.get("term_key") or term_key_for(
            doc.get("academic_year"), doc.get("semester"), doc.get("term")
        )
        if term_key and doc_term != term_key:
            continue
        candidates.append(doc)

    if source == "published_and_drafts":
        # Newest timetable per class wins (published beats draft).
        def sort_key(d):
            return (1 if timetable_status(d) == "published" else 0, d.get("created_at") or 0)

        owner: Dict[str, str] = {}
        for doc in sorted(candidates, key=sort_key, reverse=True):
            for cid in timetable_class_ids(doc):
                owner.setdefault(cid, _s(doc.get("_id")))
    else:
        owner = None

    for doc in candidates:
        tid = _s(doc.get("_id"))
        used = False
        superseded = {_s(c) for c in doc.get("superseded_class_ids") or []}
        for session in iter_sessions(doc, name_index):
            if session.class_id in exclude_classes or session.class_id in superseded:
                continue
            if owner is not None and owner.get(session.class_id) != tid:
                continue
            calendar.add_session(session)
            used = True
        if used:
            calendar.source_timetables.append(
                {"id": tid, "name": doc.get("name", ""), "status": timetable_status(doc)}
            )
    return calendar
