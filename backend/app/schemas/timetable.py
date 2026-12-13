from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, EmailStr


class DepartmentBase(BaseModel):
    name: str
    code: str


class DepartmentCreate(DepartmentBase):
    pass


class DepartmentUpdate(BaseModel):
    name: Optional[str] = None
    code: Optional[str] = None


class DepartmentResponse(DepartmentBase):
    id: str
    created_at: datetime

    class Config:
        from_attributes = True


class BatchBase(BaseModel):
    name: str
    start_time: str
    end_time: str
    period_duration: int = 60
    break_times: List[Dict[str, str]] = []
    lunch_break: Dict[str, str] = {}


class BatchCreate(BatchBase):
    pass


class BatchUpdate(BaseModel):
    name: Optional[str] = None
    start_time: Optional[str] = None
    end_time: Optional[str] = None
    period_duration: Optional[int] = None
    break_times: Optional[List[Dict[str, str]]] = None
    lunch_break: Optional[Dict[str, str]] = None


class BatchResponse(BatchBase):
    id: str
    created_at: datetime

    class Config:
        from_attributes = True


class ClassBase(BaseModel):
    name: str
    section: Optional[str] = None
    semester: Optional[int] = None
    student_count: Optional[int] = None
    department_id: Optional[str] = None
    batch_id: Optional[str] = None
    room_id: Optional[str] = None


class ClassCreate(ClassBase):
    pass


class ClassUpdate(BaseModel):
    name: Optional[str] = None
    section: Optional[str] = None
    semester: Optional[int] = None
    student_count: Optional[int] = None
    department_id: Optional[str] = None
    batch_id: Optional[str] = None
    room_id: Optional[str] = None


class ClassResponse(ClassBase):
    id: str
    created_at: datetime
    department: Optional[DepartmentResponse] = None
    batch: Optional[BatchResponse] = None

    class Config:
        from_attributes = True


class RoomBase(BaseModel):
    name: str
    code: Optional[str] = None
    capacity: Optional[int] = None
    room_type: str = "lecture"
    department_id: Optional[str] = None


class RoomCreate(RoomBase):
    pass


class RoomUpdate(BaseModel):
    name: Optional[str] = None
    code: Optional[str] = None
    capacity: Optional[int] = None
    room_type: Optional[str] = None
    department_id: Optional[str] = None


class RoomResponse(RoomBase):
    id: str
    created_at: datetime
    department: Optional[DepartmentResponse] = None

    class Config:
        from_attributes = True


class SubjectBase(BaseModel):
    name: str
    code: str
    hours_per_week: Optional[int] = None
    credits: int = 3
    requires_lab: bool = False
    department_id: Optional[str] = None
    department_ids: Optional[List[str]] = None
    batch_id: Optional[str] = None
    class_id: Optional[str] = None
    faculty_id: Optional[str] = None
    source_subject_id: Optional[str] = None


class SubjectCreate(SubjectBase):
    pass


class SubjectMapRequest(BaseModel):
    class_id: str
    faculty_id: str
    room_id: Optional[str] = None


class SubjectUpdate(BaseModel):
    name: Optional[str] = None
    code: Optional[str] = None
    hours_per_week: Optional[int] = None
    credits: Optional[int] = None
    requires_lab: Optional[bool] = None
    required_lab: Optional[bool] = None
    department_id: Optional[str] = None
    department_ids: Optional[List[str]] = None
    batch_id: Optional[str] = None
    class_id: Optional[str] = None
    faculty_id: Optional[str] = None
    source_subject_id: Optional[str] = None


class SubjectResponse(SubjectBase):
    id: str
    created_at: datetime
    assigned_class: Optional[ClassResponse] = None

    class Config:
        from_attributes = True


class FacultyBase(BaseModel):
    name: str
    email: EmailStr
    department_id: Optional[str] = None  # home department
    max_hours_per_week: int = 20
    unavailable_slots: List[Dict[str, Any]] = []
    # ── Institution-wide (common / cross-department) faculty ──
    allocation_mode: Optional[str] = None  # department | selected | common
    eligible_department_ids: Optional[List[str]] = None
    qualified_subject_codes: Optional[List[str]] = None
    qualified_subject_ids: Optional[List[str]] = None
    eligible_semesters: Optional[List[int]] = None
    eligible_batch_ids: Optional[List[str]] = None
    eligible_class_ids: Optional[List[str]] = None
    can_teach_theory: Optional[bool] = None
    can_teach_lab: Optional[bool] = None
    max_hours_per_day: Optional[int] = None
    max_consecutive_periods: Optional[int] = None
    available_days: Optional[List[str]] = None
    employment_type: Optional[str] = None  # full_time | part_time | visiting
    is_active: Optional[bool] = None


class FacultyCreate(FacultyBase):
    pass


class FacultyUpdate(BaseModel):
    name: Optional[str] = None
    email: Optional[EmailStr] = None
    department_id: Optional[str] = None
    max_hours_per_week: Optional[int] = None
    unavailable_slots: Optional[List[Dict[str, Any]]] = None
    allocation_mode: Optional[str] = None
    eligible_department_ids: Optional[List[str]] = None
    qualified_subject_codes: Optional[List[str]] = None
    qualified_subject_ids: Optional[List[str]] = None
    eligible_semesters: Optional[List[int]] = None
    eligible_batch_ids: Optional[List[str]] = None
    eligible_class_ids: Optional[List[str]] = None
    can_teach_theory: Optional[bool] = None
    can_teach_lab: Optional[bool] = None
    max_hours_per_day: Optional[int] = None
    max_consecutive_periods: Optional[int] = None
    available_days: Optional[List[str]] = None
    employment_type: Optional[str] = None
    is_active: Optional[bool] = None


class FacultyResponse(FacultyBase):
    id: str
    created_at: datetime

    class Config:
        from_attributes = True


class TimetableGenerateRequest(BaseModel):
    name: str
    academic_year: str
    semester: int
    department_ids: Optional[List[str]] = None
    batch_ids: Optional[List[str]] = None
    class_ids: Optional[List[str]] = None
    faculty_ids: Optional[List[str]] = None
    working_days: List[str] = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"]
    periods_per_day: int = 7
    start_time: str = "09:00"
    end_time: Optional[str] = None
    period_duration_mins: int = 60
    break_after_period: Optional[int] = None
    break_duration_mins: int = 15
    lunch_after_period: Optional[int] = None
    lunch_duration_mins: int = 60
    break2_after_period: Optional[int] = None
    break2_duration_mins: int = 15
    break_times: Optional[List[Dict[str, str]]] = None
    constraints_text: Optional[str] = None
    # ── Scheduling intelligence ──
    term: Optional[str] = None  # explicit term label; default derives odd/even from semester
    policy: Optional[Dict[str, Any]] = None  # see SchedulingPolicy
    use_global_commitments: bool = True
    base_timetable_id: Optional[str] = None  # incremental regeneration source
    locked_sessions: Optional[List[Dict[str, Any]]] = None
    time_limit_seconds: Optional[int] = None


class TimetableResponse(BaseModel):
    id: str
    name: str
    academic_year: str
    semester: int
    schedule_data: Dict[str, Any]
    constraints_used: Dict[str, Any]
    solver_status: str
    solve_time_seconds: float
    created_at: datetime
    status: str = "draft"
    term_key: Optional[str] = None
    version: int = 1
    parent_id: Optional[str] = None
    validation: Optional[Dict[str, Any]] = None
    quality: Optional[Dict[str, Any]] = None
    feasibility: Optional[Dict[str, Any]] = None
    requires_review: Optional[List[Dict[str, Any]]] = None
    published_at: Optional[datetime] = None

    class Config:
        from_attributes = True


class CombinedGroupBase(BaseModel):
    name: str
    subject_ids: List[str]  # class-mapped subject records taught together
    approved: bool = False
    notes: Optional[str] = None


class CombinedGroupResponse(CombinedGroupBase):
    id: str
    created_at: datetime


class SubstitutionSuggestRequest(BaseModel):
    faculty_id: str
    date: Optional[str] = None  # YYYY-MM-DD
    day: Optional[str] = None
    start_min: Optional[int] = None
    end_min: Optional[int] = None
    term_key: Optional[str] = None


class SubstitutionCreate(BaseModel):
    timetable_id: str
    absent_faculty_id: str
    substitute_faculty_id: str
    date: str
    start_min: int
    end_min: int
    subject_id: Optional[str] = None
    session_id: Optional[str] = None
    class_ids: Optional[List[str]] = None
    day: Optional[str] = None
    reason: Optional[str] = None
