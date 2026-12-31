"""Local SQLite storage. Real research data stay on the user's machine."""
from __future__ import annotations
import csv, io, json, os, sqlite3
from contextlib import contextmanager
from pathlib import Path
from .calculator import PARAMETERS, ReferencePoint, validate_points

DB_PATH = Path(os.environ.get("CONCRETE_AGE_DB", str(Path(__file__).resolve().parent.parent / "data" / "concrete_age.sqlite3")))

SCHEMA = """
CREATE TABLE IF NOT EXISTS mixes(
 id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, description TEXT NOT NULL DEFAULT '',
 tau_limit_pumping REAL, tau_limit_placing REAL, tau_limit_compaction REAL,
 source TEXT NOT NULL DEFAULT 'unvalidated');
CREATE TABLE IF NOT EXISTS reference_points(
 id INTEGER PRIMARY KEY, mix_id INTEGER NOT NULL REFERENCES mixes(id) ON DELETE CASCADE,
 tau_min REAL NOT NULL, workability_mm REAL, temp_c REAL, yield_stress_pa REAL,
 plastic_viscosity_pa_s REAL, heat_release_j_g REAL, UNIQUE(mix_id,tau_min));
CREATE TABLE IF NOT EXISTS calculations(
 id INTEGER PRIMARY KEY, mix_id INTEGER NOT NULL REFERENCES mixes(id),
 created_at TEXT DEFAULT CURRENT_TIMESTAMP, payload_json TEXT NOT NULL,
 result_json TEXT NOT NULL);
"""

@contextmanager
def connect():
    DB_PATH.parent.mkdir(parents=True,exist_ok=True)
    conn=sqlite3.connect(DB_PATH)
    conn.row_factory=sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        with conn: yield conn
    finally: conn.close()

def init_db():
    with connect() as conn:
        conn.executescript(SCHEMA)
        cols={r["name"] for r in conn.execute("PRAGMA table_info(mixes)")}
        if "source" not in cols:
            conn.execute("ALTER TABLE mixes ADD COLUMN source TEXT NOT NULL DEFAULT 'unvalidated'")
        if conn.execute("SELECT COUNT(*) FROM mixes").fetchone()[0] == 0:
            cur=conn.execute("INSERT INTO mixes(name,description,tau_limit_pumping,tau_limit_placing,tau_limit_compaction,source) VALUES(?,?,?,?,?,?)",
                ("Демо B25 П4","Синтетические данные, не результат эксперимента",135,145,155,"synthetic"))
            raw=(Path(__file__).resolve().parent.parent/"sample_reference.csv").read_bytes()
            rows=parse_csv(raw)
            conn.executemany("INSERT INTO reference_points(mix_id,tau_min,workability_mm,temp_c,yield_stress_pa,plastic_viscosity_pa_s,heat_release_j_g) VALUES(?,?,?,?,?,?,?)",
                [(cur.lastrowid,p.tau_min,*p.as_dict().values()) for p in rows])

def list_mixes():
    with connect() as c: return [dict(r) for r in c.execute("SELECT * FROM mixes ORDER BY id")]

def get_mix(mix_id):
    with connect() as c:
        r=c.execute("SELECT * FROM mixes WHERE id=?",(mix_id,)).fetchone()
        return dict(r) if r else None

def reference_points(mix_id):
    with connect() as c:
        return [dict(r) for r in c.execute("SELECT tau_min,workability_mm,temp_c,yield_stress_pa,plastic_viscosity_pa_s,heat_release_j_g FROM reference_points WHERE mix_id=? ORDER BY tau_min",(mix_id,))]

def create_mix(data):
    with connect() as c:
        cur=c.execute("INSERT INTO mixes(name,description,tau_limit_pumping,tau_limit_placing,tau_limit_compaction,source) VALUES(?,?,?,?,?,?)",
           (data["name"],data.get("description",""),data.get("tau_limit_pumping"),data.get("tau_limit_placing"),data.get("tau_limit_compaction"),"unvalidated"))
        return cur.lastrowid

def parse_csv(raw):
    if not raw or len(raw)>2_000_000:
        raise ValueError("CSV должен быть непустым и не более 2 МБ.")
    content=raw.decode("utf-8-sig")
    delimiter=";" if ";" in content.splitlines()[0] else ","
    reader=csv.DictReader(io.StringIO(content),delimiter=delimiter)
    headers=reader.fieldnames or []
    if "tau_min" not in headers or len(headers)!=len(set(headers)) or not set(headers)<=set(PARAMETERS)|{"tau_min"}:
        raise ValueError("Проверьте заголовок CSV: tau_min и допустимые названия показателей.")
    rows=[]
    for line,r in enumerate(reader,start=2):
        if None in r: raise ValueError(f"Лишние столбцы, строка {line}.")
        if not any((v or "").strip() for v in r.values()): continue
        try:
            tau=float(r["tau_min"].replace(",","."))
            vals={n:float(r[n].replace(",",".")) if (r.get(n) or "").strip() else None for n in PARAMETERS}
        except (ValueError,TypeError,AttributeError):
            raise ValueError(f"Некорректное число в строке {line}.")
        rows.append(ReferencePoint(tau,**vals))
        if len(rows)>10000: raise ValueError("Максимум 10000 эталонных точек.")
    return validate_points(rows)

def replace_reference_csv(mix_id,raw):
    rows=parse_csv(raw)
    with connect() as c:
        c.execute("DELETE FROM reference_points WHERE mix_id=?",(mix_id,))
        c.executemany("INSERT INTO reference_points(mix_id,tau_min,workability_mm,temp_c,yield_stress_pa,plastic_viscosity_pa_s,heat_release_j_g) VALUES(?,?,?,?,?,?,?)",
          [(mix_id,p.tau_min,*p.as_dict().values()) for p in rows])
        c.execute("UPDATE mixes SET source='unvalidated' WHERE id=?",(mix_id,))
    return len(rows)

def save_calculation(mix_id,payload_json,result_json):
    with connect() as c:
        return c.execute("INSERT INTO calculations(mix_id,payload_json,result_json) VALUES(?,?,?)",(mix_id,payload_json,result_json)).lastrowid

def list_calculations():
    with connect() as c:
        return [dict(r) for r in c.execute("SELECT c.id,c.created_at,m.name AS mix_name,json_extract(c.result_json,'$.tau_current_min') AS tau_current_min,json_extract(c.result_json,'$.status') AS status FROM calculations c JOIN mixes m ON c.mix_id=m.id ORDER BY c.id DESC LIMIT 100")]

def get_calculation(calc_id):
    with connect() as c:
        r=c.execute("SELECT * FROM calculations WHERE id=?",(calc_id,)).fetchone()
        if not r: return None
        return {"id":r["id"],"created_at":r["created_at"],"mix_id":r["mix_id"],"input":json.loads(r["payload_json"]),"result":json.loads(r["result_json"])}
