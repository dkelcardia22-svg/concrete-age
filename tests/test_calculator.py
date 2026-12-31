from app.calculator import ReferencePoint, estimate_technological_age, forecast_age, suitability_status


def refs():
    return [
        ReferencePoint(0, 200, 20, 40, 30, 0),
        ReferencePoint(60, 170, 21, 80, 45, 5),
        ReferencePoint(120, 110, 22, 180, 70, 17),
        ReferencePoint(180, 40, 24, 400, 120, 35),
    ]


def test_estimate_age_near_60():
    result = estimate_technological_age(refs(), {"workability_mm": 170, "temp_c": 21, "yield_stress_pa": 80, "plastic_viscosity_pa_s": 45, "heat_release_j_g": 5})
    assert abs(result["tau_tech_min"] - 60) <= 1


def test_forecast():
    assert forecast_age(80, 20, 1.0) == 100


def test_status():
    r = suitability_status(80, 90, 120, 145, 15)
    assert r["status"] == "ПРИГОДНА"
    r2 = suitability_status(120, 135, 150, 145, 15)
    assert r2["status"] == "НЕПРИГОДНА ДЛЯ ЗАДАННОГО РЕЖИМА"
