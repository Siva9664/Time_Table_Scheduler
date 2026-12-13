"""FastAPI integration tests for the scheduling-intelligence endpoints
(isolated in-memory MongoDB; production data is never touched)."""

import sys
from pathlib import Path

import mongomock
import pytest
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.security import get_current_user, get_tenant_db  # noqa: E402
from app.main import app  # noqa: E402
from app.services.simulation import DatasetBuilder  # noqa: E402

ADMIN = {"_id": "u1", "username": "admin", "is_admin": True, "tenant_db_name": "t"}


@pytest.fixture
def env():
    db = mongomock.MongoClient().api_db
    app.dependency_overrides[get_tenant_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: ADMIN
    yield db, TestClient(app)
    app.dependency_overrides.clear()


def _gen_payload(**kw):
    body = {"name": "TT", "academic_year": "2026-27", "semester": 3, "time_limit_seconds": 15}
    body.update(kw)
    return body


def _seed(db, math_hours=4, sections=1):
    b = DatasetBuilder(db)
    batch = b.batch()
    m1 = b.faculty("Math One", None, max_hours=18, qualified=["MA101"], allocation_mode="common")
    m2 = b.faculty("Math Two", None, max_hours=18, qualified=["MA101"], allocation_mode="common")
    depts = []
    for name in ("AIML", "CSE", "IT", "ECE", "EEE"):
        d = b.department(name)
        depts.append(d)
        for sec in range(sections):
            c = b.klass(name, d, batch, chr(65 + sec))
            b.subject(c, "Mathematics", "MA101", math_hours)
    return {"math": [m1, m2], "depts": depts}


def test_unauthenticated_requests_are_rejected():
    app.dependency_overrides.clear()
    client = TestClient(app)
    assert client.get("/api/timetables").status_code == 401
    assert client.post("/api/generate", json=_gen_payload()).status_code == 401


def test_feasibility_endpoint_explains_shortage(env):
    db, client = env
    _seed(db, sections=2)
    res = client.post("/api/feasibility", json=_gen_payload())
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "proven_infeasible"
    assert "4 additional teaching periods are required" in body["headline"] or any(
        "4 additional teaching periods" in i["message"] for i in body["issues"]
    )
    gen = client.post("/api/generate", json=_gen_payload())
    assert gen.status_code == 400
    assert gen.json()["detail"]["feasibility"]["status"] == "proven_infeasible"


def test_generate_publish_compare_history_restore(env):
    db, client = env
    _seed(db)
    res = client.post("/api/generate", json=_gen_payload())
    assert res.status_code == 200, res.text
    tt = res.json()
    assert tt["status"] == "draft"
    assert tt["validation"]["valid"] is True
    assert 0 < tt["quality"]["score"] <= 100
    pub = client.post(f"/api/timetables/{tt['id']}/publish")
    assert pub.status_code == 200 and pub.json()["status"] == "published"
    assert client.delete(f"/api/timetables/{tt['id']}").status_code == 409
    # Regenerate from the published version: new draft, version 2, with comparison.
    regen = client.post("/api/generate", json=_gen_payload(name="TT v2", base_timetable_id=tt["id"]))
    assert regen.status_code == 200, regen.text
    v2 = regen.json()
    assert v2["version"] == 2 and v2["parent_id"] == tt["id"]
    assert v2["constraints_used"]["comparison"]["stability"] >= 0.0
    cmp_ = client.get(f"/api/timetables/{tt['id']}/compare/{v2['id']}").json()
    assert "changed_sessions" in cmp_
    hist = client.get(f"/api/timetables/{v2['id']}/history").json()
    assert [r["version"] for r in hist["lineage"]] == [2, 1]
    assert client.post(f"/api/timetables/{v2['id']}/publish").status_code == 200
    assert db["timetables"].find_one({"name": "TT"})["status"] == "archived"
    restored = client.post(f"/api/timetables/{tt['id']}/restore").json()
    assert restored["status"] == "draft"
    val = client.post(f"/api/timetables/{restored['id']}/validate").json()
    assert val["validation"]["valid"] is True


def test_combined_group_rules(env):
    db, client = env
    b = DatasetBuilder(db)
    batch, d = b.batch(), b.department("D")
    f1, f2 = b.faculty("A", d, qualified=["X"]), b.faculty("B", d, qualified=["X"])
    c1, c2 = b.klass("C1", d, batch), b.klass("C2", d, batch)
    s1 = b.subject(c1, "X", "X", 3, f1)
    s2 = b.subject(c2, "X", "X", 3, f2)
    bad = client.post("/api/combined-groups", json={"name": "G", "subject_ids": [s1, s2], "approved": True})
    assert bad.status_code == 400 and "different faculty" in bad.json()["detail"]
    db["subjects"].update_one({"code": "X", "class_id": c2}, {"$set": {"faculty_id": f1}})
    ok = client.post("/api/combined-groups", json={"name": "G", "subject_ids": [s1, s2], "approved": True})
    assert ok.status_code == 200 and ok.json()["approved"] is True
    assert len(client.get("/api/combined-groups").json()) == 1


def test_substitution_flow_via_api(env):
    db, client = env
    b = DatasetBuilder(db)
    batch, d = b.batch(), b.department("D")
    absent = b.faculty("Absent", d, qualified=["MA"])
    other = b.faculty("Other", d, qualified=["MA"])
    c = b.klass("C", d, batch)
    b.subject(c, "Maths", "MA", 3, absent)
    tt = client.post("/api/generate", json=_gen_payload()).json()
    client.post(f"/api/timetables/{tt['id']}/publish")
    day = next(day for day, slots in next(iter(tt["schedule_data"].values()))["timetable"].items() if any(s.get("subject") for s in slots))
    sug = client.post("/api/substitutions/suggest", json={"faculty_id": absent, "day": day, "term_key": tt["term_key"]}).json()
    first = sug["affected_sessions"][0]
    assert first["candidates"][0]["faculty_id"] == other
    created = client.post(
        "/api/substitutions",
        json={"timetable_id": tt["id"], "absent_faculty_id": absent, "substitute_faculty_id": other, "date": "2026-12-14", "start_min": first["start_min"], "end_min": first["end_min"]},
    ).json()
    assert client.post(f"/api/substitutions/{created['id']}/approve").json()["status"] == "approved"
    assert client.post(f"/api/substitutions/{created['id']}/approve").status_code == 400


def test_destructive_changes_are_guarded(env):
    db, client = env
    b = DatasetBuilder(db)
    batch, d = b.batch(), b.department("D")
    f = b.faculty("F", d, qualified=["A"])
    c = b.klass("C", d, batch)
    b.subject(c, "Alpha", "A", 3, f)
    assert client.delete(f"/api/faculty/{f}").status_code == 409
    assert client.delete(f"/api/classes/{c}").status_code == 409
    tt = client.post("/api/generate", json=_gen_payload()).json()
    client.post(f"/api/timetables/{tt['id']}/publish")
    r = client.put(f"/api/faculty/{f}", json={"max_hours_per_week": 2})
    assert r.status_code == 200
    flagged = db["timetables"].find_one({"_id": __import__("bson").ObjectId(tt["id"])})
    assert flagged.get("requires_review")
    assert client.put(f"/api/faculty/{f}", json={"allocation_mode": "everyone"}).status_code == 400


def test_analytics_endpoints(env):
    db, client = env
    _seed(db)
    tt = client.post("/api/generate", json=_gen_payload()).json()
    client.post(f"/api/timetables/{tt['id']}/publish")
    matrix = client.get("/api/analytics/faculty-matrix").json()
    assert {r["name"] for r in matrix["faculty"] if r["teaching_periods"]} <= {"Math One", "Math Two"}
    assert sum(r["teaching_periods"] for r in matrix["faculty"]) == 20
    assert client.get("/api/analytics/room-utilisation").status_code == 200
    comp = client.get("/api/analytics/data-completeness").json()
    assert 0 <= comp["score"] <= 100
