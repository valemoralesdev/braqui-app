from fastapi import FastAPI, Response, UploadFile, File, Depends, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from xhtml2pdf import pisa
from sqlalchemy.orm import Session
from typing import Optional
import io, re, json

from core.physics import get_decayed_activity, calcular_fecha_extraccion, SOURCES_DB
from core.schemas import PlanBraquiterapia
from database import init_db, get_db, Medico, Paciente, Plan

app = FastAPI(title="BraquiApp API")

@app.on_event("startup")
def startup():
    init_db()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)

# ── SCHEMAS ───────────────────────────────────────────────────────────────────
class InformeData(BaseModel):
    nombre_paciente: str
    id_paciente: str
    historia_clinica: str
    diagnostico: str = ""
    medico_responsable: str = ""
    fisico_medico: str = ""
    fecha_colocacion: str
    tiempo_tratamiento_horas: float
    dosis_prescripta_braqui: float = 0
    aplicador: str
    resultado: dict

class PacienteCreate(BaseModel):
    nombre: str
    dni: str
    historia_clinica: str
    diagnostico: str = ""

class PlanCreate(BaseModel):
    paciente_id: int
    medico_id: int
    fisico_id: int
    fecha_colocacion: str
    tiempo_horas: float
    dosis_prescripta: float
    aplicador: str
    fecha_extraccion: str = ""
    asignacion_fuentes: dict = {}
    dosis_organos: dict = {}

class PlanUpdate(BaseModel):
    medico_id: int
    fisico_id: int
    fecha_colocacion: str
    tiempo_horas: float
    dosis_prescripta: float
    aplicador: str
    fecha_extraccion: str = ""
    asignacion_fuentes: dict = {}
    dosis_organos: dict = {}

# ── FUENTES Y PLAN ────────────────────────────────────────────────────────────
@app.get("/fuentes")
def listar_fuentes():
    return list(SOURCES_DB.keys())

@app.post("/procesar-plan")
def procesar_plan(plan: PlanBraquiterapia):
    fecha_fin = calcular_fecha_extraccion(plan.fecha_colocacion, plan.tiempo_tratamiento_horas)
    detalles  = {}
    for pos, f_id in plan.posiciones.items():
        if f_id:
            act = get_decayed_activity(f_id, plan.fecha_colocacion.split(" ")[0])
            detalles[pos] = {"id": f_id, "mCi": act}
    return {"status": "success", "data": {
        "paciente": plan.nombre_paciente,
        "fecha_extraccion": fecha_fin,
        "asignacion": detalles
    }}

# ── GENERAR PDF ───────────────────────────────────────────────────────────────
@app.post("/generar-pdf")
async def generar_pdf(data: InformeData):
    fuentes_html = "".join([
        f"<tr><td>{pos.upper()}</td><td>{info['id']}</td><td>{info['mCi']} mCi</td></tr>"
        for pos, info in data.resultado.get('asignacion', {}).items()
    ])
    html_content = f"""
    <html><head><meta http-equiv="Content-Type" content="text/html; charset=utf-8">
    <style>
        @page {{ size: A4; margin: 2cm; }}
        body {{ font-family: Helvetica, Arial, sans-serif; color: #1e293b; }}
        .header {{ border-bottom: 2px solid #0f172a; padding-bottom: 10px; margin-bottom: 20px; }}
        .label {{ font-size: 9pt; color: #64748b; font-weight: bold; text-transform: uppercase; }}
        .value {{ font-size: 12pt; font-weight: bold; color: #0f172a; }}
        table {{ width: 100%; border-collapse: collapse; margin-top: 10px; }}
        th {{ background-color: #0f172a; color: white; padding: 8px; text-align: left; font-size: 10pt; }}
        td {{ border-bottom: 1px solid #e2e8f0; padding: 8px; font-size: 10pt; }}
    </style></head>
    <body>
    <div class="header"><h1 style="margin:0;">BraquiApp.</h1>
    <p style="font-size:10pt;color:#64748b;">INFORME DOSIMÉTRICO</p></div>
    <table><thead><tr><th>Posición</th><th>ID Fuente</th><th>Actividad</th></tr></thead>
    <tbody>{fuentes_html}</tbody></table>
    </body></html>"""
    result = io.BytesIO()
    pisa.CreatePDF(src=io.BytesIO(html_content.encode("utf-8")), dest=result, encoding='utf-8')
    return Response(content=result.getvalue(), media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename=Informe_{data.id_paciente}.pdf"})

# ── PROFESIONALES ─────────────────────────────────────────────────────────────
@app.get("/medicos")
def listar_medicos(db: Session = Depends(get_db)):
    todos = db.query(Medico).all()
    return {
        "medicos": [{"id": m.id, "nombre": f"Dr. {m.nombre} {m.apellido}"}
                    for m in todos if m.especialidad == "medico"],
        "fisicos": [{"id": m.id, "nombre": f"{m.nombre} {m.apellido}"}
                    for m in todos if m.especialidad == "fisico"],
    }

# ── PACIENTES ─────────────────────────────────────────────────────────────────
@app.get("/pacientes")
def listar_pacientes(q: Optional[str] = None, db: Session = Depends(get_db)):
    query = db.query(Paciente)
    if q:
        query = query.filter(
            Paciente.nombre.ilike(f"%{q}%") |
            Paciente.dni.ilike(f"%{q}%") |
            Paciente.historia_clinica.ilike(f"%{q}%")
        )
    return [{"id": p.id, "nombre": p.nombre, "dni": p.dni,
             "historia_clinica": p.historia_clinica, "diagnostico": p.diagnostico}
            for p in query.order_by(Paciente.nombre).all()]

@app.post("/pacientes")
def crear_o_actualizar_paciente(data: PacienteCreate, db: Session = Depends(get_db)):
    existente = db.query(Paciente).filter(Paciente.dni == data.dni).first()
    if existente:
        existente.nombre           = data.nombre
        existente.historia_clinica = data.historia_clinica
        existente.diagnostico      = data.diagnostico
        db.commit(); db.refresh(existente)
        return {"id": existente.id, "created": False}
    nueva = Paciente(**data.dict())
    db.add(nueva); db.commit(); db.refresh(nueva)
    return {"id": nueva.id, "created": True}

@app.get("/pacientes/{paciente_id}/planes")
def historial_paciente(paciente_id: int, db: Session = Depends(get_db)):
    p = db.query(Paciente).filter(Paciente.id == paciente_id).first()
    if not p:
        raise HTTPException(status_code=404, detail="Paciente no encontrada")
    planes = [{
        "id":                pl.id,
        "fecha_colocacion":  pl.fecha_colocacion,
        "fecha_extraccion":  pl.fecha_extraccion,
        "aplicador":         pl.aplicador,
        "dosis_prescripta":  pl.dosis_prescripta,
        "tiempo_horas":      pl.tiempo_horas,
        "medico":            f"Dr. {pl.medico.nombre} {pl.medico.apellido}",
        "medico_id":         pl.medico_id,
        "fisico":            f"{pl.fisico.nombre} {pl.fisico.apellido}",
        "fisico_id":         pl.fisico_id,
        "asignacion_fuentes": json.loads(pl.asignacion_fuentes),
        "dosis_organos":      json.loads(pl.dosis_organos),
        "fecha_creacion":    pl.fecha_creacion.isoformat() if pl.fecha_creacion else "",
    } for pl in p.planes]
    return {
        "paciente": {"id": p.id, "nombre": p.nombre, "dni": p.dni,
                     "historia_clinica": p.historia_clinica, "diagnostico": p.diagnostico},
        "planes": sorted(planes, key=lambda x: x["fecha_creacion"], reverse=True)
    }

# ── PLANES ────────────────────────────────────────────────────────────────────
@app.post("/planes")
def guardar_plan(data: PlanCreate, db: Session = Depends(get_db)):
    plan = Plan(
        paciente_id=data.paciente_id,
        medico_id=data.medico_id,
        fisico_id=data.fisico_id,
        fecha_colocacion=data.fecha_colocacion,
        tiempo_horas=data.tiempo_horas,
        dosis_prescripta=data.dosis_prescripta,
        aplicador=data.aplicador,
        fecha_extraccion=data.fecha_extraccion,
        asignacion_fuentes=json.dumps(data.asignacion_fuentes),
        dosis_organos=json.dumps(data.dosis_organos),
    )
    db.add(plan); db.commit(); db.refresh(plan)
    return {"id": plan.id, "status": "saved"}

@app.put("/planes/{plan_id}")
def actualizar_plan(plan_id: int, data: PlanUpdate, db: Session = Depends(get_db)):
    plan = db.query(Plan).filter(Plan.id == plan_id).first()
    if not plan:
        raise HTTPException(status_code=404, detail="Plan no encontrado")
    plan.medico_id         = data.medico_id
    plan.fisico_id         = data.fisico_id
    plan.fecha_colocacion  = data.fecha_colocacion
    plan.tiempo_horas      = data.tiempo_horas
    plan.dosis_prescripta  = data.dosis_prescripta
    plan.aplicador         = data.aplicador
    plan.fecha_extraccion  = data.fecha_extraccion
    plan.asignacion_fuentes = json.dumps(data.asignacion_fuentes)
    plan.dosis_organos      = json.dumps(data.dosis_organos)
    db.commit(); db.refresh(plan)
    return {"id": plan.id, "status": "updated"}

@app.delete("/planes/{plan_id}")
def eliminar_plan(plan_id: int, db: Session = Depends(get_db)):
    plan = db.query(Plan).filter(Plan.id == plan_id).first()
    if not plan:
        raise HTTPException(status_code=404, detail="Plan no encontrado")
    db.delete(plan); db.commit()
    return {"status": "ok"}

@app.delete("/pacientes/{paciente_id}")
def eliminar_paciente(paciente_id: int, db: Session = Depends(get_db)):
    paciente = db.query(Paciente).filter(Paciente.id == paciente_id).first()
    if not paciente:
        raise HTTPException(status_code=404, detail="Paciente no encontrado")
    db.query(Plan).filter(Plan.paciente_id == paciente_id).delete()
    db.delete(paciente); db.commit()
    return {"status": "ok"}

# ── ECLIPSE PDF ───────────────────────────────────────────────────────────────
from pypdf import PdfReader

def _extraer_texto_eclipse(b: bytes) -> str:
    reader = PdfReader(io.BytesIO(b))
    return "\n".join(p.extract_text() or "" for p in reader.pages)

def _normalizar_texto(txt: str) -> str:
    txt = txt.replace("\xa0", " ")
    txt = re.sub(r'(\d),(\d)', r'\1.\2', txt)
    return re.sub(r'\s+', ' ', txt).strip()

def _parsear_reference_points(txt: str) -> dict:
    res = {"recto":"","vejiga":"","sigma":"","ad":"","ai":"","bd":"","bi":"","i":"","ii":"","iii":""}
    
    # Acotar a la sección Reference Points (antes de Reference Lines)
    m_ini = re.search(r'(?:Reference\s+Points|Puntos\s+de\s+referencia|Point\s+ID)', txt, re.IGNORECASE)
    if m_ini:
        idx = m_ini.start()
        m_fin = re.search(r'(?:Reference\s+Lines|L[íi]neas\s+de\s+referencia)', txt[idx:], re.IGNORECASE)
        bloque = txt[idx : idx + m_fin.start()] if m_fin else txt[idx:]
        bloque_norm = _normalizar_texto(bloque)

        # Cortar por cada punto conocido para aislar su fila sin depender del formato de columnas
        tokens = list(re.finditer(
            r'\b(Ad|Ai|Bd|Bi|Recto|Rectum|Vejiga|Bladder|Sigma|Sigmoide|Sigmoid|Punto\s+I{1,3}|I{1,3}|NS_Artifact|SUMA\s+ADP)\b',
            bloque_norm,
            re.IGNORECASE
        ))

        for i, m in enumerate(tokens):
            pid = re.sub(r'\s+', ' ', m.group(1).strip().lower())
            if "artifact" in pid or "suma" in pid:
                continue

            inicio = m.end()
            fin = tokens[i + 1].start() if i + 1 < len(tokens) else len(bloque_norm)
            tramo = bloque_norm[inicio:fin]

            # Exigir coordenadas (cm) y dosis (cGy) para asegurar que es fila de punto y no el Volume ID repetido
            if "cm" not in tramo.lower():
                continue

            dosis_cgy = re.findall(r'(\d+(?:\.\d+)?)\s*cGy', tramo, re.IGNORECASE)
            if not dosis_cgy:
                continue

            # La segunda dosis en cGy es Total Dose (si hay solo una, toma esa)
            dosis_total = dosis_cgy[1] if len(dosis_cgy) >= 2 else dosis_cgy[0]

            if pid == "ad":                           res["ad"] = dosis_total
            elif pid == "ai":                         res["ai"] = dosis_total
            elif pid == "bd":                         res["bd"] = dosis_total
            elif pid == "bi":                         res["bi"] = dosis_total
            elif "rect" in pid:                       res["recto"] = dosis_total
            elif "vejiga" in pid or "bladder" in pid: res["vejiga"] = dosis_total
            elif "sigm" in pid:                       res["sigma"] = dosis_total
            elif pid in ("punto i", "i"):             res["i"] = dosis_total
            elif pid in ("punto ii", "ii"):           res["ii"] = dosis_total
            elif pid in ("punto iii", "iii"):         res["iii"] = dosis_total

    # Respaldo independiente por órgano desde Reference Lines:
    # Si recto, vejiga o sigma no estaban en Reference Points (o no había Reference Points),
    # toma el máximo de dosis total de su línea correspondiente.
    if not res["recto"] or not res["vejiga"] or not res["sigma"]:
        lineas = _parsear_reference_lines(txt)
        for organo in ("recto", "vejiga", "sigma"):
            if not res[organo] and lineas.get(organo):
                res[organo] = lineas[organo]

    return res

def _parsear_reference_lines(txt: str) -> dict:
    """Extrae la dosis total máxima a lo largo de cada Reference Line (Recto, Vejiga, Sigma)."""
    res = {"recto": "", "vejiga": "", "sigma": ""}
    m_ini = re.search(r'(?:Reference\s+Lines|L[íi]neas\s+de\s+referencia)', txt, re.IGNORECASE)
    if not m_ini:
        return res

    bloque_norm = _normalizar_texto(txt[m_ini.start():])
    organos = list(re.finditer(
        r'(?:L[íi]nea\s+de\s+|Reference\s+Line\s+)?\b(Recto|Rectum|Vejiga|Bladder|Sigma|Sigmoide|Sigmoid)\b',
        bloque_norm,
        re.IGNORECASE
    ))

    # Cada fila de una Reference Line tiene: 3 coords en cm + Dosis Fracción cGy + Dosis Total cGy + Rel. Dose %
    fila_patron = re.compile(
        r'-?\d+(?:\.\d+)?\s*cm\s+-?\d+(?:\.\d+)?\s*cm\s+-?\d+(?:\.\d+)?\s*cm\s+'
        r'(\d+(?:\.\d+)?)\s*cGy\s+(\d+(?:\.\d+)?)\s*cGy\s+\d+(?:\.\d+)?\s*%',
        re.IGNORECASE
    )

    for i, m in enumerate(organos):
        nombre = m.group(1).lower()
        inicio = m.end()
        fin = organos[i + 1].start() if i + 1 < len(organos) else len(bloque_norm)
        sub = bloque_norm[inicio:fin]

        # group(2) es Total Dose
        dosis = [float(d.group(2)) for d in fila_patron.finditer(sub)]
        if not dosis:
            continue

        maximo = f"{max(dosis):.1f}"
        if "rect" in nombre:
            res["recto"] = maximo
        elif "vejiga" in nombre or "bladder" in nombre:
            res["vejiga"] = maximo
        elif "sigm" in nombre:
            res["sigma"] = maximo

    return res

def _parsear_seed_collections(txt: str) -> dict:
    """Devuelve {app_source_id: eclipse_treatment_mCi} aislando cada bloque de Seed Collection."""
    txt_norm = _normalizar_texto(txt)
    result = {}

    bloques = re.split(r'(?:Seed\s+Collection\s+ID|ID\s+conjunto\s+de\s+semillas)\s*:\s*', txt_norm, flags=re.IGNORECASE)

    for bloque in bloques[1:]:
        corte = re.search(r'(?:Reference\s+Points|Puntos\s+de\s+referencia|Patient\s*:|Page\s*:)', bloque, re.IGNORECASE)
        sub = bloque[:corte.start()] if corte else bloque[:600]

        m_treat = re.search(r'(?:Treatment\s+Activity|Actividad\s+del\s+tratamiento)\s*:\s*(\d+(?:\.\d+)?)\s*mCi', sub, re.IGNORECASE)
        m_cal = re.search(r'(?:Calibration\s+Activity|Actividad\s+de\s+calibraci[óo]n)\s*:\s*(\d+(?:\.\d+)?)\s*mCi', sub, re.IGNORECASE)

        if not m_treat:
            continue

        treat_act = float(m_treat.group(1))
        cal_act = float(m_cal.group(1)) if m_cal else None

        matched_id = None
        for sid in SOURCES_DB.keys():
            if re.search(re.escape(sid), sub, re.IGNORECASE):
                matched_id = sid
                break

        if not matched_id and cal_act is not None and SOURCES_DB:
            matched = min(SOURCES_DB.values(), key=lambda s: abs(s["act_init"] - cal_act))
            if abs(matched["act_init"] - cal_act) <= 0.25:
                matched_id = matched["id"]

        if matched_id:
            result[matched_id] = treat_act

    return result

@app.post("/procesar-eclipse")
async def procesar_eclipse(archivo: UploadFile = File(...)):
    try:
        texto = _extraer_texto_eclipse(await archivo.read())
        datos = _parsear_reference_points(texto)
        datos["actividades"] = _parsear_seed_collections(texto)
        return {"status": "success", "datos": datos}
    except Exception as e:
        return {"status": "error", "error": str(e)}