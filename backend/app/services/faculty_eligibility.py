"""Faculty eligibility rules.

A faculty member has ONE identity, ONE availability calendar and ONE workload
across the whole institution. Whether they may teach a given subject for a
given class is decided here, from explicit configuration only:

* Department authorisation (``allocation_mode``):
    - ``department`` (default): home department only
    - ``selected``: home department + ``eligible_department_ids``
    - ``common``: every department
* Subject qualification: ``qualified_subject_codes`` / ``qualified_subject_ids``,
  or an existing explicit administrator mapping of the same subject
  (a "verified subject mapping").
* Academic eligibility (optional): ``eligible_semesters``, ``eligible_class_ids``,
  ``eligible_batch_ids``.
* Session type: ``can_teach_theory`` / ``can_teach_lab`` (default True).

Marking a faculty member "common" never implies they are qualified for every
subject — qualification is always checked separately. Nothing here silently
expands teaching permissions.
"""

from typing import Any, Dict, Iterable, List, Optional, Set

ALLOCATION_MODES = {"department", "selected", "common"}


def _s(value: Any) -> str:
    return str(value) if value is not None else ""


def _norm_code(value: Any) -> str:
    return "".join(ch for ch in _s(value).upper() if ch.isalnum())


def subject_identity_keys(subject: Dict[str, Any]) -> Set[str]:
    """Keys that identify the *catalogue* subject a class mapping derives from."""
    keys = set()
    sid = _s(subject.get("_id"))
    if sid:
        keys.add(f"id:{sid}")
    src = _s(subject.get("source_subject_id"))
    if src:
        keys.add(f"id:{src}")
    code = _norm_code(subject.get("code"))
    if code:
        keys.add(f"code:{code}")
    return keys


def allocation_mode(faculty: Dict[str, Any]) -> str:
    mode = _s(faculty.get("allocation_mode")).strip().lower() or "department"
    if faculty.get("is_common") is True and mode == "department":
        mode = "common"
    return mode if mode in ALLOCATION_MODES else "department"


def authorised_departments(faculty: Dict[str, Any]) -> Optional[Set[str]]:
    """Departments the faculty may teach for; ``None`` means all departments."""
    mode = allocation_mode(faculty)
    if mode == "common":
        return None
    depts = {_s(faculty.get("department_id"))} if faculty.get("department_id") else set()
    if mode == "selected":
        depts |= {_s(d) for d in faculty.get("eligible_department_ids") or [] if d}
    return depts


def is_department_authorised(faculty: Dict[str, Any], department_id: Any) -> bool:
    allowed = authorised_departments(faculty)
    if allowed is None:
        return True
    if not department_id:
        # A class with no department can only be served by common faculty or
        # by an explicit assignment.
        return False
    return _s(department_id) in allowed


def declared_qualification_keys(faculty: Dict[str, Any]) -> Set[str]:
    keys = {f"code:{_norm_code(c)}" for c in faculty.get("qualified_subject_codes") or [] if _norm_code(c)}
    keys |= {f"id:{_s(i)}" for i in faculty.get("qualified_subject_ids") or [] if i}
    return keys


def is_academically_eligible(
    faculty: Dict[str, Any], class_doc: Optional[Dict[str, Any]]
) -> bool:
    if not class_doc:
        return True
    sems = faculty.get("eligible_semesters") or []
    if sems:
        try:
            if int(class_doc.get("semester")) not in {int(s) for s in sems}:
                return False
        except (TypeError, ValueError):
            return False
    class_ids = {_s(c) for c in faculty.get("eligible_class_ids") or [] if c}
    if class_ids and _s(class_doc.get("_id")) not in class_ids:
        return False
    batch_ids = {_s(b) for b in faculty.get("eligible_batch_ids") or [] if b}
    if batch_ids and _s(class_doc.get("batch_id")) not in batch_ids:
        return False
    return True


def can_teach_session_type(faculty: Dict[str, Any], requires_lab: bool) -> bool:
    if requires_lab:
        return faculty.get("can_teach_lab", True) is not False
    return faculty.get("can_teach_theory", True) is not False


class EligibilityIndex:
    """Pre-computed qualification evidence for a set of faculty and subjects."""

    def __init__(self, faculty_docs: Iterable[Dict[str, Any]], subject_docs: Iterable[Dict[str, Any]]):
        self.faculty = {_s(f["_id"]): f for f in faculty_docs}
        # Verified mappings: an administrator explicitly mapped faculty F to a
        # class-instance of subject S. That is evidence F is qualified for S.
        self.mapped_keys: Dict[str, Set[str]] = {fid: set() for fid in self.faculty}
        for subj in subject_docs:
            fid = _s(subj.get("faculty_id"))
            if fid and not subj.get("_auto_assigned"):
                self.mapped_keys.setdefault(fid, set()).update(subject_identity_keys(subj))

    def qualification_evidence(self, faculty_id: str, subject: Dict[str, Any]) -> Optional[str]:
        fac = self.faculty.get(_s(faculty_id))
        if not fac:
            return None
        keys = subject_identity_keys(subject)
        if keys & declared_qualification_keys(fac):
            return "declared_qualification"
        if keys & self.mapped_keys.get(_s(faculty_id), set()):
            return "verified_mapping"
        return None

    def eligible_candidates(
        self,
        subject: Dict[str, Any],
        class_doc: Optional[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        """Faculty who are authorised AND qualified to teach ``subject`` for ``class_doc``."""
        result = []
        dept = class_doc.get("department_id") if class_doc else None
        requires_lab = bool(subject.get("requires_lab"))
        for fid, fac in self.faculty.items():
            if fac.get("is_active") is False:
                continue
            evidence = self.qualification_evidence(fid, subject)
            if not evidence:
                continue
            if not is_department_authorised(fac, dept):
                continue
            if not is_academically_eligible(fac, class_doc):
                continue
            if not can_teach_session_type(fac, requires_lab):
                continue
            result.append({"faculty": fac, "evidence": evidence})
        return result

    def explain_ineligibility(
        self, faculty_id: str, subject: Dict[str, Any], class_doc: Optional[Dict[str, Any]]
    ) -> List[str]:
        fac = self.faculty.get(_s(faculty_id))
        if not fac:
            return ["faculty record not found"]
        reasons = []
        if not self.qualification_evidence(faculty_id, subject):
            reasons.append("no declared qualification or verified mapping for this subject")
        dept = class_doc.get("department_id") if class_doc else None
        if not is_department_authorised(fac, dept):
            reasons.append(f"not authorised for department {dept or '(none)'} (mode: {allocation_mode(fac)})")
        if not is_academically_eligible(fac, class_doc):
            reasons.append("not eligible for this semester/batch/class")
        if not can_teach_session_type(fac, bool(subject.get("requires_lab"))):
            reasons.append("not permitted for this session type (theory/lab)")
        return reasons
