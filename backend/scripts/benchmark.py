"""Scheduler performance benchmark on synthetic institutions.

Uses an in-memory MongoDB (mongomock) — never a real database.

    python scripts/benchmark.py [small medium large extended] [--time-limit 120]

Prints one JSON line per size with load/model/solve timings, peak memory,
variable counts, status and quality.
"""

import argparse
import json
import sys
import time
import tracemalloc
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import mongomock  # noqa: E402

from app.services.academic_policy import SchedulingPolicy  # noqa: E402
from app.services.feasibility import analyze_feasibility  # noqa: E402
from app.services.quality import score_timetable  # noqa: E402
from app.services.scheduler import TimetableScheduler  # noqa: E402
from app.services.simulation import generate_institution  # noqa: E402
from app.services.validation import validate_timetable  # noqa: E402

SIZES = {
    # departments, classes/dept, faculty/dept   (≈ classes, faculty)
    "small": (1, 3, 15),
    "medium": (5, 3, 15),
    "large": (10, 5, 20),
    "extended": (20, 5, 25),
}


def bench(name: str, time_limit: int, workers: int) -> dict:
    depts, cpd, fpd = SIZES[name]
    db = mongomock.MongoClient().bench
    generate_institution(
        db,
        departments=depts,
        classes_per_department=cpd,
        subjects_per_class=5,
        hours_per_subject=4,
        faculty_per_department=fpd,
        lab_every=5,
        common_math_faculty=max(2, depts),
        math_hours=4,
        seed=11,
    )
    tracemalloc.start()
    sched = TimetableScheduler(
        db, ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"], 7,
        time_limit_seconds=time_limit, policy=SchedulingPolicy(), num_search_workers=workers, random_seed=1,
    )
    t0 = time.perf_counter()
    sched.load_data()
    sched._sync_periods_per_day_to_batch_timings()
    t_load = time.perf_counter() - t0
    t0 = time.perf_counter()
    report = analyze_feasibility(sched)
    t_feas = time.perf_counter() - t0
    t0 = time.perf_counter()
    assigned, failed = sched._auto_assign_faculty_to_unassigned_subjects()
    t_assign = time.perf_counter() - t0
    t0 = time.perf_counter()
    sched.create_variables()
    sched.add_constraints()
    t_model = time.perf_counter() - t0
    result = sched.solve()
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    out = {
        "size": name,
        "classes": len(sched.classes),
        "faculty": len(sched.faculty),
        "subjects": len(sched.subjects),
        "feasibility": report["status"],
        "auto_assigned": len(assigned),
        "unassignable": len(failed),
        "slot_vars": len(sched.variables),
        "room_vars": len(sched.room_variables),
        "load_s": round(t_load, 2),
        "feasibility_s": round(t_feas, 2),
        "assign_s": round(t_assign, 2),
        "model_build_s": round(t_model, 2),
        "solve_s": round(result["solve_time"], 2),
        "status": result["status"],
        "peak_mem_mb": round(peak / 1e6, 1),
    }
    if result.get("schedule"):
        v = validate_timetable(db, result["schedule"])
        out["valid"] = v["valid"]
        out["quality"] = score_timetable(result["schedule"], v)["score"]
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("sizes", nargs="*", default=["small", "medium"])
    ap.add_argument("--time-limit", type=int, default=120)
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()
    for size in args.sizes:
        print(json.dumps(bench(size, args.time_limit, args.workers)), flush=True)
