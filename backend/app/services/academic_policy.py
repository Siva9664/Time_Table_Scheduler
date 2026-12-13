"""Institution-configurable scheduling policies.

Universal rules (no double-booking of a faculty member, room or student group,
required contact hours, qualified teaching) are enforced unconditionally by the
scheduler and validator. Everything that legitimately differs between
institutions lives here, each with a conservative, documented default.

See docs/BUSINESS_RULES.md for the rationale behind every default.
"""

from dataclasses import asdict, dataclass, fields
from typing import Any, Dict, Optional


@dataclass
class SchedulingPolicy:
    # ── Contact hours ────────────────────────────────────────────────────
    # When False (default) every subject must receive exactly its required
    # weekly contact hours or generation fails with an explanation. When True
    # the solver may leave shortages; such a timetable is reported as PARTIAL
    # and can never be published.
    allow_partial_schedule: bool = False
    # Fill otherwise-free class periods with bounded extra theory periods
    # (credit-weighted). Off by default: extra lectures consume real faculty
    # capacity and are not part of the approved curriculum. When enabled,
    # extras still respect every faculty workload limit.
    fill_free_periods: bool = False
    # Maximum periods of the same theory subject per class per day.
    max_same_subject_per_day: int = 2

    # ── Faculty ──────────────────────────────────────────────────────────
    # Used only when a faculty record has no max_hours_per_week.
    default_faculty_max_hours_per_week: int = 20
    # Weekly workload limit is a hard constraint by default.
    enforce_faculty_weekly_limit: bool = True
    # Automatic faculty assignment for unmapped subjects only picks faculty
    # with a verified qualification (qualified_subject_codes/ids or an
    # existing explicit mapping of the same subject). Never "any faculty".
    auto_assign_faculty: bool = True
    # Persist automatic assignments back to the subject records. Off by
    # default: the generated timetable records its own faculty per session.
    persist_auto_assignments: bool = False

    # ── Rooms ────────────────────────────────────────────────────────────
    # Lab subjects may only use lab rooms unless explicitly allowed.
    allow_lab_in_non_lab_room: bool = False

    # ── Combined classes ─────────────────────────────────────────────────
    # Legacy behaviour treated two same-named subjects fixed to the same slot
    # as one combined lecture. Combined teaching now requires an approved
    # combined group; enable this only to reproduce legacy imports.
    infer_combined_from_fixed_slots: bool = False

    # ── Global commitments ───────────────────────────────────────────────
    # Which saved timetables block faculty/rooms during generation:
    #   "published"            – only published timetables (default)
    #   "published_and_drafts" – published plus the newest draft per class
    commitment_source: str = "published"

    # ── Regeneration ─────────────────────────────────────────────────────
    # Weight of the "keep previous assignment" objective when regenerating
    # from a base timetable (0 disables minimal-disruption).
    stability_weight: int = 20000

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> "SchedulingPolicy":
        policy = cls()
        if not data:
            return policy
        known = {f.name: f for f in fields(cls)}
        for key, value in data.items():
            if key not in known or value is None:
                continue
            current = getattr(policy, key)
            try:
                if isinstance(current, bool):
                    value = value if isinstance(value, bool) else str(value).lower() in {"1", "true", "yes"}
                elif isinstance(current, int):
                    value = int(value)
                else:
                    value = str(value)
            except (TypeError, ValueError):
                continue
            setattr(policy, key, value)
        if policy.commitment_source not in {"published", "published_and_drafts"}:
            policy.commitment_source = "published"
        policy.max_same_subject_per_day = max(1, policy.max_same_subject_per_day)
        policy.default_faculty_max_hours_per_week = max(0, policy.default_faculty_max_hours_per_week)
        policy.stability_weight = max(0, policy.stability_weight)
        return policy

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# Credit → contact hours/week mapping used when hours_per_week is not given.
CREDITS_TO_HOURS: Dict[int, int] = {1: 1, 2: 2, 3: 3, 4: 4, 5: 5, 6: 6}


def required_weekly_hours(subject: Dict[str, Any]) -> int:
    """Required weekly contact periods for a class-subject mapping.

    Explicit ``hours_per_week`` (> 0) wins. Otherwise hours derive from
    credits. A subject explicitly recorded with 0 credits and no hours has no
    scheduled contact time (the feasibility report flags it for review) —
    it is NOT silently given the 3-credit default.
    """
    raw = subject.get("hours_per_week")
    try:
        if raw is not None and int(raw) > 0:
            return int(raw)
    except (TypeError, ValueError):
        pass
    credits = subject.get("credits")
    if credits is None or credits == "":
        credits = 3
    try:
        credits = int(credits)
    except (TypeError, ValueError):
        credits = 3
    if credits <= 0:
        return 0
    return CREDITS_TO_HOURS.get(credits, credits)
