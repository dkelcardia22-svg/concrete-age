"""Research-only age inference on a piecewise-linear reference trajectory."""
from __future__ import annotations
from dataclasses import dataclass
from math import sqrt, isfinite, isclose
from statistics import stdev
from typing import Optional, Sequence

PARAMETERS = ("workability_mm", "temp_c", "yield_stress_pa",
              "plastic_viscosity_pa_s", "heat_release_j_g")

@dataclass(frozen=True)
class ReferencePoint:
    tau_min: float
    workability_mm: Optional[float] = None
    temp_c: Optional[float] = None
    yield_stress_pa: Optional[float] = None
    plastic_viscosity_pa_s: Optional[float] = None
    heat_release_j_g: Optional[float] = None

    def as_dict(self):
        return {name: getattr(self, name) for name in PARAMETERS}

def validate_points(points):
    if not 2 <= len(points) <= 10000:
        raise ValueError("Нужно от 2 до 10000 эталонных точек.")
    pts = sorted(points, key=lambda p: p.tau_min)
    for p in pts:
        if not isfinite(p.tau_min) or not 0 <= p.tau_min <= 1e6:
            raise ValueError("Возраст эталона должен быть конечным и неотрицательным.")
        for name, v in p.as_dict().items():
            if v is not None and (not isfinite(v) or abs(v)>1e9 or (name != "temp_c" and v < 0)):
                raise ValueError(f"Недопустимое эталонное значение: {name}.")
    if any(a.tau_min >= b.tau_min for a,b in zip(pts, pts[1:])):
        raise ValueError("Возраст каждой эталонной точки должен быть уникальным.")
    return pts

def interpolate_reference(points, tau_min):
    pts = validate_points(points)
    if not pts[0].tau_min <= tau_min <= pts[-1].tau_min:
        raise ValueError("Интерполяция за пределами эталона запрещена.")
    if tau_min == pts[-1].tau_min:
        return pts[-1]
    for a,b in zip(pts,pts[1:]):
        if a.tau_min <= tau_min <= b.tau_min:
            f = (tau_min-a.tau_min)/(b.tau_min-a.tau_min)
            values = {n: (getattr(a,n)+(getattr(b,n)-getattr(a,n))*f
                          if getattr(a,n) is not None and getattr(b,n) is not None else None)
                      for n in PARAMETERS}
            if f == 0: return a
            if f == 1: return b
            return ReferencePoint(tau_min, **values)
    raise ValueError("Эталонная точка не найдена.")

def default_sigmas(points):
    result = {}
    for n in PARAMETERS:
        vals = [getattr(p,n) for p in points]
        if all(v is not None for v in vals):
            s = stdev(vals)
            if isfinite(s) and s > 1e-12: result[n] = s
    return result

def estimate_technological_age(points: Sequence[ReferencePoint], factual,
                               sigmas=None, weights=None, step_min=1.0):
    pts = validate_points(points)
    if not isfinite(step_min) or step_min <= 0:
        raise ValueError("Шаг графика должен быть положительным.")
    scales = default_sigmas(pts)
    for n,v in (sigmas or {}).items():
        if n not in PARAMETERS or not isfinite(v) or not 1e-12<=v<=1e12:
            raise ValueError("Масштабы нормирования должны быть положительными.")
        scales[n] = v
    for n,v in (weights or {}).items():
        if n not in PARAMETERS or not isfinite(v) or not 0<=v<=1e12:
            raise ValueError("Веса должны быть конечными и неотрицательными.")
    for n,v in factual.items():
        if n not in PARAMETERS or (v is not None and (not isfinite(v) or (n!="temp_c" and v<0))):
            raise ValueError("Недопустимое фактическое значение.")
    used = [n for n in PARAMETERS if factual.get(n) is not None
            and n in scales and all(getattr(p,n) is not None for p in pts)
            and (weights is None or weights.get(n,1)>0)]
    if len(used)<2:
        raise ValueError("Нужны минимум два сопоставимых параметра на всей эталонной кривой.")
    w={n:(weights or {}).get(n,1.0) for n in used}
    total=sum(w.values()); w={n:v/total for n,v in w.items()}
    # Fixed parameter set and normalization on every interval: comparable distances.
    def vector(p): return [sqrt(w[n])*getattr(p,n)/scales[n] for n in used]
    target=[sqrt(w[n])*factual[n]/scales[n] for n in used]
    candidates=[]; profile=[]
    span=pts[-1].tau_min-pts[0].tau_min
    graphstep=max(step_min,span/600)
    for a,b in zip(pts,pts[1:]):
        va=vector(a); vb=vector(b)
        d=[y-x for x,y in zip(va,vb)]
        denominator=sum(z*z for z in d)
        def dist(f): return sqrt(sum((x+z*f-y)**2 for x,z,y in zip(va,d,target)))
        f=0 if denominator<=1e-24 else max(0,min(1,sum(z*(y-x) for x,z,y in zip(va,d,target))/denominator))
        delta=b.tau_min-a.tau_min
        candidates.append((a.tau_min+delta*f,dist(f)))
        if denominator<=1e-24: candidates.append((b.tau_min,dist(1)))
        count=max(1,min(600,int(delta/graphstep)+1))
        for i in range(count):
            u=i/count;profile.append({"tau_min":a.tau_min+delta*u,"distance":dist(u)})
    best=min(candidates,key=lambda x:(x[1],x[0]))
    minima=sorted(set(round(t,8) for t,d in candidates if isclose(d,best[1],rel_tol=1e-8,abs_tol=1e-10)))
    age=min(t for t,d in candidates if isclose(d,best[1],rel_tol=1e-8,abs_tol=1e-10))
    profile.append({"tau_min":pts[-1].tau_min,"distance":sqrt(sum((x-y)**2 for x,y in zip(vector(pts[-1]),target)))})
    profile.append({"tau_min":age,"distance":best[1]}); profile.sort(key=lambda r:r["tau_min"])
    return {"tau_tech_min":age,"distance_min":best[1],
            "reference_at_tau":interpolate_reference(pts,age).as_dict(),
            "used_parameters":used,"sigmas":{n:scales[n] for n in used},
            "weights":w,"distance_profile":profile,"equivalent_minima_min":minima,
            "ambiguous":len(minima)>1,"boundary":isclose(age,pts[0].tau_min) or isclose(age,pts[-1].tau_min),
            "reference_range_min":[pts[0].tau_min,pts[-1].tau_min]}

def forecast_age(tau_current_min, minutes_from_control, age_rate_factor=1.0):
    if not all(isfinite(v) for v in (tau_current_min,minutes_from_control,age_rate_factor)):
        raise ValueError("Параметры прогноза должны быть конечными.")
    if tau_current_min<0 or minutes_from_control<0 or age_rate_factor<=0:
        raise ValueError("Возраст и интервал неотрицательны, коэффициент строго положительный.")
    return tau_current_min + minutes_from_control*age_rate_factor

def suitability_status(tau_current, tau_start, tau_end, tau_limit, warning_margin_min=15.0):
    if not all(isfinite(v) for v in (tau_current,tau_start,tau_end,tau_limit,warning_margin_min)) or not 0<=tau_current<=tau_start<=tau_end or tau_limit<=0 or warning_margin_min<0:
        raise ValueError("Некорректные параметры технологического сценария.")
    residual_current=tau_limit-tau_current; residual_end=tau_limit-tau_end
    if residual_end < 0:
        status="НЕПРИГОДНА ДЛЯ ЗАДАННОГО РЕЖИМА"
    elif residual_end <= warning_margin_min:
        status="ОГРАНИЧЕННЫЙ РЕСУРС"
    else:
        status="ПРИГОДНА"
    return {"status":status,"residual_current_min":residual_current,"residual_end_min":residual_end,
            "tau_limit_min":tau_limit,"tau_start_min":tau_start,"tau_end_min":tau_end}
