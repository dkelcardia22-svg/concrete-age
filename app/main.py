"""Concrete Age research prototype: local FastAPI, no telemetry or external requests."""
from __future__ import annotations
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
import json, sqlite3, hashlib
from pathlib import Path
from typing import Literal
from fastapi import FastAPI, File, HTTPException, UploadFile, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware
from pydantic import BaseModel, ConfigDict, Field, AwareDatetime
from .calculator import PARAMETERS, ReferencePoint, estimate_technological_age, forecast_age, suitability_status
from .db import (create_mix, get_mix, init_db, list_mixes, reference_points,
                 replace_reference_csv, save_calculation, list_calculations, get_calculation)

APP_DIR=Path(__file__).resolve().parent
@asynccontextmanager
async def lifespan(app):
    init_db()
    yield
app=FastAPI(title="Concrete Age / Технологический возраст",version="0.2.0",lifespan=lifespan)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost","127.0.0.1","testserver"])
app.mount("/static",StaticFiles(directory=APP_DIR/"static"),name="static")

@app.middleware("http")
async def same_origin_writes(request: Request, call_next):
    if request.method not in {"GET","HEAD","OPTIONS"}:
        origin=request.headers.get("origin")
        host=request.headers.get("host")
        if origin and origin not in {f"http://{host}",f"https://{host}"}:
            return JSONResponse({"detail":"Cross-origin writes are not allowed."},status_code=403)
        if request.headers.get("sec-fetch-site") in {"cross-site","same-site"}:
            return JSONResponse({"detail":"Cross-site writes are not allowed."},status_code=403)
    return await call_next(request)

class Model(BaseModel):
    model_config=ConfigDict(extra="forbid",allow_inf_nan=False,str_strip_whitespace=True)

class MixCreate(Model):
    name: str=Field(min_length=1,max_length=150)
    description: str=Field(default="",max_length=2000)
    tau_limit_pumping: float|None=Field(None,gt=0,le=100000)
    tau_limit_placing: float|None=Field(None,gt=0,le=100000)
    tau_limit_compaction: float|None=Field(None,gt=0,le=100000)

class Scenario(Model):
    name: str=Field(min_length=1,max_length=80)
    wait_min: float=Field(ge=0,le=100000)
    duration_min: float=Field(gt=0,le=100000)

class CalculationRequest(Model):
    batch_label: str=Field(default="",max_length=150)
    mix_id: int=Field(gt=0)
    operation: Literal["pumping","placing","compaction"]
    mixed_at: AwareDatetime
    arrived_at: AwareDatetime
    controlled_at: AwareDatetime
    placing_start_at: AwareDatetime
    placing_end_at: AwareDatetime
    workability_mm: float|None=Field(None,ge=0,le=1e9)
    temp_c: float|None=Field(None,ge=-273.15,le=1e9)
    yield_stress_pa: float|None=Field(None,ge=0,le=1e9)
    plastic_viscosity_pa_s: float|None=Field(None,ge=0,le=1e9)
    heat_release_j_g: float|None=Field(None,ge=0,le=1e9)
    drum_rpm: float|None=Field(None,ge=0,le=100000)
    drum_rotation_min: float|None=Field(None,ge=0,le=100000)
    fill_ratio_pct: float|None=Field(None,ge=0,le=100)
    torque_nm: float|None=Field(None,ge=0,le=1e9)
    drive_power_kw: float|None=Field(None,ge=0,le=1e9)
    age_rate_factor: float=Field(1.0,ge=0.000001,le=10000)
    warning_margin_min: float=Field(15,ge=0,le=100000)
    weights: dict[str,float]|None=None
    sigmas: dict[str,float]|None=None
    scenarios: list[Scenario]=Field(default_factory=list,max_length=10)

@app.get("/")
def index(): return FileResponse(APP_DIR/"static"/"index.html")

@app.get("/api/mixes")
def api_mixes(): return list_mixes()

@app.post("/api/mixes",status_code=201)
def api_create_mix(payload: MixCreate):
    if all(getattr(payload,k) is None for k in ("tau_limit_pumping","tau_limit_placing","tau_limit_compaction")):
        raise HTTPException(400,"Укажите хотя бы один предельный возраст.")
    try: return {"id":create_mix(payload.model_dump())}
    except sqlite3.IntegrityError: raise HTTPException(409,"Такой состав уже существует.")

@app.get("/api/mixes/{mix_id}/reference")
def api_reference(mix_id:int):
    if not get_mix(mix_id): raise HTTPException(404,"Состав не найден.")
    return reference_points(mix_id)

@app.post("/api/mixes/{mix_id}/reference/import")
async def api_import_reference(mix_id:int,file:UploadFile=File(...)):
    if not get_mix(mix_id): raise HTTPException(404,"Состав не найден.")
    try: return {"imported":replace_reference_csv(mix_id,await file.read(2_000_001))}
    except (ValueError,UnicodeError) as e: raise HTTPException(400,str(e))

def minutes(a,b): return (b-a).total_seconds()/60

@app.post("/api/calculate")
def api_calculate(payload: CalculationRequest):
    mix=get_mix(payload.mix_id)
    if mix is None: raise HTTPException(404,"Состав не найден.")
    dates=[payload.mixed_at,payload.arrived_at,payload.controlled_at,payload.placing_start_at,payload.placing_end_at]
    if any(b<a for a,b in zip(dates,dates[1:])) or dates[-1]==dates[-2]:
        raise HTTPException(400,"Времена должны идти по порядку; окончание операции позже начала.")
    calendar_age=minutes(dates[0],dates[2]); transport=minutes(dates[0],dates[1])
    if calendar_age>100000 or minutes(dates[2],dates[-1])>100000:
        raise HTTPException(400,"Интервал слишком большой для прототипа.")
    limit=mix.get("tau_limit_"+payload.operation)
    if limit is None: raise HTTPException(400,"Для выбранной операции не задан предельный возраст.")
    refs_raw=reference_points(payload.mix_id)
    factual={n:getattr(payload,n) for n in PARAMETERS}
    try:
        est=estimate_technological_age([ReferencePoint(**r) for r in refs_raw],factual,payload.sigmas,payload.weights)
        age=est["tau_tech_min"]; factor=payload.age_rate_factor
        start=minutes(dates[2],dates[3]); end=minutes(dates[2],dates[4])
        def scenario(name,wait,duration):
            future_start=forecast_age(age,wait,factor)
            future_end=forecast_age(age,wait+duration,factor)
            outcome=suitability_status(age,future_start,future_end,limit,payload.warning_margin_min)
            return {"name":name,"wait_min":wait,"duration_min":duration,**outcome,
                    "clock_margin_min":outcome["residual_end_min"]/factor,
                    "outside_reference":future_end>est["reference_range_min"][1]}
        planned=scenario("Заданный режим",start,end-start)
        alternatives=[scenario(s.name,s.wait_min,s.duration_min) for s in payload.scenarios]
    except (ValueError,OverflowError,ArithmeticError) as e: raise HTTPException(400,str(e))
    warnings=["Исследовательский расчёт: эталоны, пределы и коэффициент прогноза не подтверждены для производственных решений.",
       "Гидромеханические параметры сохраняются как история партии; пока они не изменяют оценку возраста или коэффициент прогноза.",
       "Границы пригодности в модели условны; программа не является разрешением на подачу или укладку."]
    if mix["source"]=="synthetic": warnings.insert(0,"Используются исключительно синтетические демонстрационные данные.")
    if len(est["used_parameters"])<3: warnings.append("Использованы менее трёх сопоставимых параметров.")
    if est["ambiguous"]: warnings.append("Найдены равноценные минимумы; возраст не идентифицируется однозначно.")
    if est["boundary"]: warnings.append("Минимум на границе эталонной кривой; экстраполяция не выполняется.")
    if planned["outside_reference"]: warnings.append("Прогноз выходит за диапазон эталона и является только условной линейной оценкой.")
    threshold_delta=(limit-age)/factor
    turns=(payload.drum_rpm*payload.drum_rotation_min if payload.drum_rpm is not None and payload.drum_rotation_min is not None else None)
    provenance={"model_version":"0.2.0","source":mix["source"],"mix":mix,
        "reference_sha256":hashlib.sha256(json.dumps(refs_raw,sort_keys=True,allow_nan=False).encode()).hexdigest(),
        "reference_points":refs_raw}
    result={**planned,**est,"tau_current_min":age,"calendar_age_at_control_min":calendar_age,
        "transport_duration_min":transport,"control_duration_min":minutes(dates[1],dates[2]),
        "total_drum_turns":turns,"age_rate_factor":factor,"threshold_clock_min":threshold_delta,
        "threshold_at":(dates[2]+timedelta(minutes=threshold_delta)).isoformat() if abs(threshold_delta)<1000000 else None,
        "alternatives":alternatives,"warnings":warnings,"provenance":provenance,"research_only":True,
        "identification_status":"ambiguous" if est["ambiguous"] else "boundary" if est["boundary"] else "estimated"}
    calc_id=save_calculation(payload.mix_id,payload.model_dump_json(),json.dumps(result,ensure_ascii=False,allow_nan=False))
    return {"id":calc_id,**result}

@app.get("/api/calculations")
def api_calculations(): return list_calculations()

@app.get("/api/calculations/{calc_id}")
def api_calculation(calc_id:int):
    r=get_calculation(calc_id)
    if not r: raise HTTPException(404,"Расчёт не найден.")
    return r

@app.get("/api/calculations/{calc_id}/export")
def api_export(calc_id:int):
    r=get_calculation(calc_id)
    if not r: raise HTTPException(404,"Расчёт не найден.")
    return JSONResponse(r,headers={"Content-Disposition":f'attachment; filename="concrete-age-{calc_id}.json"'})
