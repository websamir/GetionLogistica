"""
GestionLogistica - Sincronizacion desde SQL Server hacia Supabase
Fuente: v_logistica_desp_realizados_app + documentos + conductores_sakk

Instalar (una sola vez):
    pip install pyodbc requests python-dotenv

Ejecutar:
    python sync_logistica.py
    python sync_logistica.py --mes 2026-11   # mes especifico
    python sync_logistica.py --forzar        # ignorar restriccion de horario

Programar (Programador de tareas de Windows, cada hora 7-20 h):
    python C:\Automatizaciones\sync_logistica\sync_logistica.py >> C:\Automatizaciones\sync_logistica\log.txt 2>&1
"""

import os, sys, logging, datetime, math, re, argparse, pyodbc, requests
from pathlib import Path
from calendar import monthrange
from dotenv import load_dotenv

BASE = Path(__file__).parent
load_dotenv(BASE / "config.env")

# ── Configuración ─────────────────────────────────────────────────────────────
SQL_CONN = (
    "DRIVER={ODBC Driver 17 for SQL Server};"
    f"SERVER={os.getenv('SQL_SERVER', '')};"
    f"DATABASE={os.getenv('SQL_DB', '')};"
    "Trusted_Connection=yes;"
)

SUPABASE_URL     = os.getenv("SUPABASE_URL")
SUPABASE_SVC_KEY = os.getenv("SUPABASE_SVC_KEY")

HORA_INICIO = 7
HORA_FIN    = 20

# Mapeo placa → clave conductor (igual que excel_parser.py)
CONDUCTORES_PLACAS = {
    "WGX-062": "ROA",      "WGX062": "ROA",
    "WGX-060": "MARTINEZ", "WGX060": "MARTINEZ",
    "TDU-499": "MARIN",    "TDU499": "MARIN",
    "WGV-233": "MENDOZA",  "WGV233": "MENDOZA",
    "WGX-061": "NIÑO",     "WGX061": "NIÑO",
    "WGD-149": "RICO",     "WGD149": "RICO",
}
CONDUCTORES_KEYS = list(dict.fromkeys(CONDUCTORES_PLACAS.values()))  # únicos en orden

# Festivos Colombia 2025-2027 (igual que excel_parser.py)
_FESTIVOS_CO = {
    datetime.date(a, m, d)
    for d, m, a in [
        (1,1,2025),(6,1,2025),(24,3,2025),(17,4,2025),(18,4,2025),
        (1,5,2025),(2,6,2025),(23,6,2025),(30,6,2025),(20,7,2025),
        (7,8,2025),(18,8,2025),(13,10,2025),(3,11,2025),(17,11,2025),
        (8,12,2025),(25,12,2025),
        (1,1,2026),(12,1,2026),(23,3,2026),(2,4,2026),(3,4,2026),
        (1,5,2026),(18,5,2026),(8,6,2026),(15,6,2026),(29,6,2026),
        (20,7,2026),(7,8,2026),(17,8,2026),(12,10,2026),(2,11,2026),
        (16,11,2026),(8,12,2026),(25,12,2026),
        (1,1,2027),(11,1,2027),(22,3,2027),(25,3,2027),(26,3,2027),
        (1,5,2027),(10,5,2027),(31,5,2027),(7,6,2027),(5,7,2027),
        (20,7,2027),(7,8,2027),(16,8,2027),(18,10,2027),(1,11,2027),
        (15,11,2027),(8,12,2027),(25,12,2027),
    ]
}

# ── Logging ───────────────────────────────────────────────────────────────────
LOG_DIR = Path(r"C:\Automatizaciones\sync_logistica")
LOG_DIR.mkdir(parents=True, exist_ok=True)
logging.basicConfig(
    filename=LOG_DIR / "log.txt",
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    encoding="utf-8",
)
log = logging.getLogger()
_ch = logging.StreamHandler(sys.stdout)
_ch.setLevel(logging.INFO)
_ch.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
log.addHandler(_ch)

# ── Helpers ───────────────────────────────────────────────────────────────────
def rango_mes(mes_str):
    """'YYYY-MM' → (fecha_inicio_mes_anterior, fecha_fin_mes_actual)"""
    year, month = int(mes_str[:4]), int(mes_str[5:7])
    ultimo = monthrange(year, month)[1]
    fin = f"{year}-{month:02d}-{ultimo}"
    ini_m = month - 1 or 12
    ini_y = year if month > 1 else year - 1
    ini = f"{ini_y}-{ini_m:02d}-01"
    return ini, fin

def dias_habiles(fecha_ini_str, fecha_fin_str):
    """Días hábiles entre dos fechas (lun-sáb, sin festivos CO). Positivo = tarde."""
    try:
        fi = datetime.date.fromisoformat(str(fecha_ini_str)[:10])
        ff = datetime.date.fromisoformat(str(fecha_fin_str)[:10])
        if fi == ff:
            return 0
        sign = 1 if ff > fi else -1
        start, end = (fi, ff) if sign == 1 else (ff, fi)
        habiles = 0
        cur = start + datetime.timedelta(days=1)
        while cur <= end:
            if cur.weekday() != 6 and cur not in _FESTIVOS_CO:
                habiles += 1
            cur += datetime.timedelta(days=1)
        return sign * habiles
    except Exception:
        return None

def tipo_es_mt(tipo):
    return bool(re.match(r"^NT", str(tipo or "").strip(), re.IGNORECASE))

def detect_cond_key(nombre_raw, placa_raw=""):
    p = str(placa_raw or "").strip().upper()
    c = str(nombre_raw or "").strip().upper()
    if p in CONDUCTORES_PLACAS:
        return CONDUCTORES_PLACAS[p]
    if c in CONDUCTORES_KEYS:
        return c
    for k in CONDUCTORES_KEYS:
        if k in c:
            return k
    return "SIN_ASIGNAR"

def calc_bono(dif_dias, es_mt):
    """Esquema de bono por entrega (igual que app.py)."""
    if es_mt or dif_dias is None:
        return 0
    if dif_dias <= 1:  return  6000
    if dif_dias <= 2:  return  5000
    if dif_dias <= 5:  return  4000
    if dif_dias <= 10: return  -400
    if dif_dias <= 20: return  -800
    return -2000

def r0(n):
    return int(round(float(n or 0)))

# ── Query SQL Server ──────────────────────────────────────────────────────────
SQL_QUERY_LOGISTICA = """
SELECT
    conductores_sakk.nombre                                AS nombre,
    v_logistica_desp_realizados_app.placa                  AS placa,
    documentos.tipo                                        AS tipo,
    tipo_transacciones.descripcion                         AS descripcion,
    documentos.numero                                      AS numero,
    v_terceros_direcciones.nombres                         AS nombres,
    v_terceros_direcciones.ciudad                          AS ciudad,
    v_terceros_direcciones.dpto                            AS dpto,
    documentos.bodega                                      AS bodega,
    v_logistica_desp_realizados_app.total_trans            AS total_trans,
    v_logistica_desp_realizados_app.peso_total             AS peso_total,
    documentos.fecha_hora                                  AS fecha_hora,
    v_logistica_desp_realizados_app.fec_promesa_entrega    AS fec_promesa_entrega,
    v_logistica_desp_realizados_app.fec_entrega_logistica  AS fec_entrega_logistica,
    v_logistica_desp_realizados_app.diferencia_fecha_horas AS diferencia_fecha_horas
FROM documentos
INNER JOIN v_terceros_direcciones
       ON  documentos.nit              = v_terceros_direcciones.nit
       AND documentos.codigo_direccion = v_terceros_direcciones.codigo_direccion
LEFT  JOIN v_logistica_desp_realizados_app
       ON  documentos.tipo   = v_logistica_desp_realizados_app.tipo
       AND documentos.numero = v_logistica_desp_realizados_app.numero
INNER JOIN conductores_sakk
       ON  v_logistica_desp_realizados_app.placa = conductores_sakk.placa
INNER JOIN tipo_transacciones
       ON  documentos.tipo = tipo_transacciones.tipo
WHERE documentos.sw IN (1)
  AND documentos.fecha >= ?
  AND documentos.fecha <= ?
  AND documentos.concepto IN (2, 6, 5, 16)
  AND conductores_sakk.unidad_despachos <> '999'
ORDER BY conductores_sakk.nombre, documentos.fecha_hora
"""

def consultar_logistica(fecha_ini, fecha_fin):
    log.info("Conectando a SQL Server (logistica) rango %s → %s ...", fecha_ini, fecha_fin)
    with pyodbc.connect(SQL_CONN, timeout=60) as conn:
        cursor = conn.cursor()
        cursor.execute(SQL_QUERY_LOGISTICA, fecha_ini, fecha_fin)
        cols = [c[0] for c in cursor.description]
        rows = [dict(zip(cols, row)) for row in cursor.fetchall()]
    log.info("%s filas obtenidas de v_logistica_desp_realizados_app.", f"{len(rows):,}")
    if not rows:
        raise ValueError("La consulta no devolvió filas para ese rango.")
    return rows

# ── Procesamiento ─────────────────────────────────────────────────────────────
def procesar_logistica(rows, mes):
    """
    Calcula stats por conductor y construye el documento para Supabase.
    Devuelve (doc_gerencia, doc_facturas_raw).
    """
    ahora = datetime.datetime.utcnow().isoformat() + "Z"
    hoy   = datetime.date.today().isoformat()

    # Acumuladores por conductor
    conds = {}   # clave → dict de acumuladores

    facturas_list = []  # lista plana de facturas (para doc raw)

    for r in rows:
        nombre_raw = str(r.get("nombre") or "")
        placa_raw  = str(r.get("placa")  or "").strip().upper()
        cond_key   = detect_cond_key(nombre_raw, placa_raw)

        tipo   = str(r.get("tipo") or "").strip().upper()
        es_mt  = tipo_es_mt(tipo)

        fec_fact  = str(r.get("fecha_hora")               or "")[:10] or None
        fec_entr  = str(r.get("fec_entrega_logistica")    or "")[:10] or None
        fec_prom  = str(r.get("fec_promesa_entrega")      or "")[:10] or None

        # Calcular días hábiles desde factura hasta entrega
        dif_dias = dias_habiles(fec_fact, fec_entr) if (fec_fact and fec_entr) else None

        peso  = float(r.get("peso_total")  or 0)
        valor = float(r.get("total_trans") or 0)
        bono  = calc_bono(dif_dias, es_mt) if fec_entr else 0

        # Inicializar conductor
        if cond_key not in conds:
            conds[cond_key] = {
                "nombre":   nombre_raw,
                "placa":    placa_raw,
                "pedidos":  0,  # non-MT total
                "entregadas": 0,
                "pendientes": 0,
                "notas_traslado": 0,
                "a_tiempo": 0,  # entregadas <= 5 dias
                "h24": 0,       # entregadas <= 1 dia
                "d2":  0,       # entregadas <= 2 dias
                "d0":  0,       # entregadas mismo dia
                "tarde_leve":  0,   # 6-10 dias
                "tarde_media": 0,   # 11-20 dias
                "tarde_alta":  0,   # > 20 dias
                "peso_total":  0.0,
                "bono_c":      0,
                "entregas_por_dia": {},  # fecha → {ok, tarde}
            }

        c = conds[cond_key]

        if es_mt:
            c["notas_traslado"] += 1
            continue  # notas traslado no suman a pedidos ni bono

        c["pedidos"] += 1
        c["peso_total"] += peso

        if not es_mt and not fec_entr:
            c["pendientes"] += 1
            continue

        # Entregada
        c["entregadas"] += 1
        c["bono_c"]     += bono

        if dif_dias is not None:
            if dif_dias <= 0: c["d0"]  += 1
            if dif_dias <= 1: c["h24"] += 1
            if dif_dias <= 2: c["d2"]  += 1
            if dif_dias <= 5: c["a_tiempo"] += 1
            elif dif_dias <= 10: c["tarde_leve"]  += 1
            elif dif_dias <= 20: c["tarde_media"] += 1
            else:                c["tarde_alta"]  += 1

        # Distribución por día de entrega
        if fec_entr:
            dkey = fec_entr[:10]
            if dkey not in c["entregas_por_dia"]:
                c["entregas_por_dia"][dkey] = {"ok": 0, "tarde": 0}
            if dif_dias is not None and dif_dias <= 5:
                c["entregas_por_dia"][dkey]["ok"]    += 1
            else:
                c["entregas_por_dia"][dkey]["tarde"] += 1

        # Fila plana para el doc raw
        facturas_list.append({
            "cond_key":   cond_key,
            "num":        str(r.get("numero") or ""),
            "tipo":       tipo,
            "cliente":    str(r.get("nombres") or ""),
            "ciudad":     str(r.get("ciudad")  or ""),
            "bodega":     str(r.get("bodega")  or ""),
            "placa":      placa_raw,
            "valor":      round(valor),
            "peso":       round(peso, 1),
            "fec_fact":   fec_fact,
            "fec_prom":   fec_prom,
            "fec_entr":   fec_entr,
            "dif_dias":   dif_dias,
            "es_mt":      es_mt,
        })

    # Construir stats finales por conductor
    stats_list = []
    for clave, c in conds.items():
        ent = c["entregadas"]
        pct = round(c["a_tiempo"] / ent * 100) if ent > 0 else 0
        tarde_total = ent - c["a_tiempo"]
        stats_list.append({
            "cond_key":       clave,
            "nombre":         c["nombre"],
            "placa":          c["placa"],
            "pedidos":        c["pedidos"],
            "entregadas":     ent,
            "pendientes":     c["pendientes"],
            "notas_traslado": c["notas_traslado"],
            "a_tiempo":       c["a_tiempo"],
            "pct_tiempo":     pct,
            "h24":            c["h24"],
            "d2":             c["d2"],
            "d0":             c["d0"],
            "tarde":          tarde_total,
            "tarde_leve":     c["tarde_leve"],
            "tarde_media":    c["tarde_media"],
            "tarde_alta":     c["tarde_alta"],
            "peso_total":     round(c["peso_total"], 1),
            "bono_c":         r0(c["bono_c"]),
            "bono_a":         r0(c["bono_c"] / 2),
            "entregas_por_dia": c["entregas_por_dia"],
        })

    # Totales generales
    total_entregadas = sum(s["entregadas"] for s in stats_list)
    total_pendientes = sum(s["pendientes"] for s in stats_list)
    total_a_tiempo   = sum(s["a_tiempo"]   for s in stats_list)
    total_tarde      = total_entregadas - total_a_tiempo
    pct_global       = round(total_a_tiempo / total_entregadas * 100) if total_entregadas else 0

    doc_gerencia = {
        "mes":            mes,
        "actualizado":    ahora,
        "corte":          hoy,
        "por":            "sync_logistica.py",
        "archivo":        "SQL Server · invesakk · v_logistica_desp_realizados_app",
        "totales": {
            "entregadas":  total_entregadas,
            "pendientes":  total_pendientes,
            "a_tiempo":    total_a_tiempo,
            "tarde":       total_tarde,
            "pct_tiempo":  pct_global,
        },
        "conductores": sorted(stats_list, key=lambda x: x["nombre"]),
    }

    doc_facturas = {
        "mes":         mes,
        "actualizado": ahora,
        "total":       len(facturas_list),
        "facturas":    facturas_list,
    }

    log.info(
        "Procesado: %s conductores | %s entregadas | %s pendientes | %s%% a tiempo",
        len(stats_list), total_entregadas, total_pendientes, pct_global
    )

    return doc_gerencia, doc_facturas

# ── Supabase upsert ───────────────────────────────────────────────────────────
def upsert_doc(path, data):
    url = f"{SUPABASE_URL}/rest/v1/docs"
    headers = {
        "apikey":        SUPABASE_SVC_KEY,
        "Authorization": f"Bearer {SUPABASE_SVC_KEY}",
        "Content-Type":  "application/json",
        "Prefer":        "resolution=merge-duplicates",
    }
    payload = {
        "path":       path,
        "parent":     path.rsplit("/", 1)[0] if "/" in path else "",
        "id":         path.rsplit("/", 1)[-1],
        "data":       data,
        "updated_at": datetime.datetime.utcnow().isoformat() + "Z",
    }
    r = requests.post(url, headers=headers, json=payload, timeout=30)
    if r.status_code not in (200, 201):
        raise RuntimeError(f"Supabase [{path}] {r.status_code}: {r.text[:300]}")
    log.info("Supabase %s → OK", path)

# ── Main ──────────────────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(description="Sync GestionLogistica → Supabase")
    parser.add_argument("--mes",    default=None, help="Mes YYYY-MM (default: mes actual)")
    parser.add_argument("--forzar", action="store_true", help="Ignorar restriccion de horario")
    args = parser.parse_args()

    hora = datetime.datetime.now().hour
    if not args.forzar and not (HORA_INICIO <= hora < HORA_FIN):
        log.info("Fuera de horario (%d:xx) — no se ejecuta.", hora)
        sys.exit(0)

    if not SUPABASE_URL or not SUPABASE_SVC_KEY:
        raise EnvironmentError("Faltan SUPABASE_URL o SUPABASE_SVC_KEY en config.env")

    mes = args.mes or datetime.datetime.now().strftime("%Y-%m")
    fecha_ini, fecha_fin = rango_mes(mes)

    print(f"\n{'='*60}")
    print(f"  INVESAKK SAS — Sync GestionLogistica → Supabase")
    print(f"  Mes: {mes}  |  Rango: {fecha_ini} → {fecha_fin}")
    print(f"{'='*60}\n")

    log.info("=== Inicio sync logistica mes=%s ===", mes)

    filas = consultar_logistica(fecha_ini, fecha_fin)
    doc_ger, doc_facts = procesar_logistica(filas, mes)

    upsert_doc(f"logistica/stats/{mes}",    doc_ger)
    upsert_doc(f"logistica/facturas/{mes}", doc_facts)

    print(f"\n  ✓ Sync completado — mes {mes}")
    print(f"    Conductores  : {len(doc_ger['conductores'])}")
    print(f"    Entregadas   : {doc_ger['totales']['entregadas']}")
    print(f"    Pendientes   : {doc_ger['totales']['pendientes']}")
    print(f"    % A tiempo   : {doc_ger['totales']['pct_tiempo']}%")
    log.info("=== Fin sync logistica OK ===")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        log.exception("FALLO: %s", e)
        print(f"\n  [ERROR] {e}")
        sys.exit(1)
