from math import isclose
import pytest
from fastapi.testclient import TestClient
from app import db
from app.calculator import ReferencePoint, estimate_technological_age
from app.main import app

@pytest.fixture
def client(tmp_path,monkeypatch):
    monkeypatch.setattr(db,"DB_PATH",tmp_path/"test.sqlite3")
    with TestClient(app) as c: yield c

def test_exact_fractional_minimum():
    # Independently calculated: both x(t)=10+t and y(t)=20+2t;
    # x=12.75,y=25.5 uniquely identify 2.75 minutes.
    refs=[ReferencePoint(0,10,20),ReferencePoint(10,20,40)]
    r=estimate_technological_age(refs,{"workability_mm":12.75,"temp_c":25.5})
    assert r["tau_tech_min"]==pytest.approx(2.75,abs=1e-8)
    assert r["distance_min"]==pytest.approx(0,abs=1e-10)

def test_ambiguous_curve():
    refs=[ReferencePoint(0,10,20),ReferencePoint(10,20,30),ReferencePoint(20,10,20)]
    r=estimate_technological_age(refs,{"workability_mm":15,"temp_c":25})
    assert r["ambiguous"]
    assert r["equivalent_minima_min"]==[5,15]

def test_gaps_require_fixed_metric():
    refs=[ReferencePoint(0,10,20),ReferencePoint(10,20,None),ReferencePoint(20,30,40)]
    with pytest.raises(ValueError): estimate_technological_age(refs,{"workability_mm":20,"temp_c":30})

def test_duplicate_or_nonfinite_rejected():
    with pytest.raises(ValueError):
        db.parse_csv(b"tau_min,workability_mm,temp_c\n0,10,20\n0,15,22\n")
    with pytest.raises(ValueError):
        db.parse_csv(b"tau_min,workability_mm,temp_c\n0,10,20\n5,nan,22\n")

def test_weighting_and_scales():
    refs=[ReferencePoint(0,10,20,30),ReferencePoint(10,20,30,40)]
    r=estimate_technological_age(refs,{"workability_mm":15,"temp_c":25,"yield_stress_pa":999},
        sigmas={"workability_mm":2,"temp_c":1},weights={"workability_mm":2,"temp_c":3,"yield_stress_pa":0})
    assert r["tau_tech_min"]==pytest.approx(5)
    assert sum(r["weights"].values())==pytest.approx(1)
    assert "yield_stress_pa" not in r["used_parameters"]

def test_boundary():
    refs=[ReferencePoint(0,10,20),ReferencePoint(10,20,30)]
    r=estimate_technological_age(refs,{"workability_mm":99,"temp_c":99})
    assert r["boundary"] and r["tau_tech_min"]==10

def test_import_calculation_export(client):
    created=client.post("/api/mixes",json={"name":"Synthetic fixture","tau_limit_placing":100})
    assert created.status_code==201
    mix=created.json()["id"]
    csv=b"tau_min,workability_mm,temp_c\n0,10,20\n20,30,40\n100,110,120\n"
    assert client.post(f"/api/mixes/{mix}/reference/import",files={"file":("sample.csv",csv,"text/csv")}).json()["imported"]==3
    old=client.get(f"/api/mixes/{mix}/reference").json()
    bad=client.post(f"/api/mixes/{mix}/reference/import",files={"file":("bad.csv",b"tau_min,workability_mm,temp_c\n0,10,20\n0,30,40\n","text/csv")})
    assert bad.status_code==400
    assert client.get(f"/api/mixes/{mix}/reference").json()==old
    payload={"mix_id":mix,"operation":"placing","batch_label":"Synthetic only",
        "mixed_at":"2026-12-31T23:20:00+03:00","arrived_at":"2026-12-31T23:50:00+03:00",
        "controlled_at":"2027-01-01T00:00:00+03:00","placing_start_at":"2027-01-01T00:10:00+03:00",
        "placing_end_at":"2027-01-01T00:40:00+03:00","workability_mm":35,"temp_c":45,
        "age_rate_factor":2,"drum_rpm":3,"drum_rotation_min":30,
        "scenarios":[{"name":"Shorter","wait_min":5,"duration_min":20}]}
    r=client.post("/api/calculate",json=payload)
    assert r.status_code==200,r.text
    j=r.json()
    # Independently expected: t=25, 40*2+25=105, clock reserve (100-105)/2=-2.5.
    assert j["tau_current_min"]==pytest.approx(25,abs=1e-8)
    assert j["calendar_age_at_control_min"]==40
    assert j["tau_end_min"]==105
    assert j["clock_margin_min"]==-2.5
    assert j["total_drum_turns"]==90
    assert j["alternatives"][0]["tau_end_min"]==75
    assert j["research_only"] is True and j["outside_reference"]
    report=client.get(f"/api/calculations/{j['id']}/export")
    assert report.status_code==200 and "attachment" in report.headers["content-disposition"]
    assert report.json()["result"]["provenance"]["reference_points"]==old
    assert report.json()["input"]["batch_label"]=="Synthetic only"
    assert len(client.get("/api/calculations").json())==1
    broken=payload|{"placing_start_at":payload["placing_end_at"]}
    assert client.post("/api/calculate",json=broken).status_code==400
    assert len(client.get("/api/calculations").json())==1

def test_cross_site_write_denied(client):
    r=client.post("/api/mixes",json={"name":"X","tau_limit_placing":90},headers={"Origin":"https://outside.invalid"})
    assert r.status_code==403

def test_demo_import_and_static_ui(client):
    assert client.get("/").status_code==200
    assert client.get("/static/app.js").status_code==200
    assert client.get("/static/sample_reference.csv").status_code==200
    assert client.get("/api/mixes").json()[0]["source"]=="synthetic"
