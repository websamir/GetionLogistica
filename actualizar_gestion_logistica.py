"""
Sync automático — Gestión Logística INVESAKK SAS
NIT 802014471-6 · Barranquilla, Colombia

Qué hace:
  1. Consulta SQL Server con la vista v_logistica_desp_realizados_app.
  2. Filtra por el mes activo (por defecto el mes actual).
  3. Convierte los datos a Excel temporal.
  4. Sube el Excel a la API de GestionLogistica vía JWT.
  5. Registra todo en log.txt.

Uso:
    python actualizar_gestion_logistica.py              # mes actual
    python actualizar_gestion_logistica.py --mes 2026-11  # mes específico

Requisitos (instalar una sola vez):
    pip install pyodbc pandas openpyxl requests

Variables de entorno (configurar una sola vez con setx):
    GL_USUARIO   usuario API (default: admin)
    GL_CLAVE     clave API   (default: admin2026)
    GL_API_URL   URL base    (default: https://getionlogistica.onrender.com)
    SQL_SERVER   nombre o IP del servidor SQL Server
    SQL_DB       nombre de la base de datos
    SQL_USER     usuario SQL (vacío = Windows Auth)
    SQL_PASS     clave SQL   (vacío = Windows Auth)
"""
import os
import sys
import logging
import tempfile
import argparse
from datetime import datetime, date
from calendar import monthrange
from pathlib import Path

import pyodbc
import pandas as pd
import requests

# ─── CONFIGURACIÓN ───────────────────────────────────────────────────────────
CARPETA    = Path(r"C:\Automatizaciones\gestion_logistica")
URL_BASE   = os.environ.get("GL_API_URL",  "https://getionlogistica.onrender.com")
GL_USUARIO = os.environ.get("GL_USUARIO",  "admin")
GL_CLAVE   = os.environ.get("GL_CLAVE",    "admin2026")

SQL_SERVER = os.environ.get("SQL_SERVER", "")
SQL_DB     = os.environ.get("SQL_DB",     "")
SQL_USER   = os.environ.get("SQL_USER",   "")   # vacío = Windows Auth
SQL_PASS   = os.environ.get("SQL_PASS",   "")

HORA_INICIO = 7     # 7 AM inclusive
HORA_FIN    = 20    # 8 PM exclusive

# ─── LOGGING ─────────────────────────────────────────────────────────────────
CARPETA.mkdir(parents=True, exist_ok=True)
logging.basicConfig(
    filename=CARPETA / "log.txt",
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    encoding="utf-8",
)
log = logging.getLogger()

# También mostrar en consola
_ch = logging.StreamHandler(sys.stdout)
_ch.setLevel(logging.INFO)
_ch.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
log.addHandler(_ch)


# ─── RANGO DE FECHAS POR MES ─────────────────────────────────────────────────
def rango_mes(mes_str: str) -> tuple[str, str]:
    """
    Recibe 'YYYY-MM' y devuelve (fecha_inicio, fecha_fin) en formato YYYY-MM-DD
    cubriendo todo el mes más los 30 días anteriores (para pedidos abiertos).
    """
    year, month = int(mes_str[:4]), int(mes_str[5:7])
    ultimo_dia  = monthrange(year, month)[1]
    fin  = f"{year}-{month:02d}-{ultimo_dia}"
    # Inicio: primer día del mes anterior para capturar pedidos que vienen de antes
    if month == 1:
        inicio = f"{year-1}-12-01"
    else:
        inicio = f"{year}-{month-1:02d}-01"
    return inicio, fin


# ─── QUERY SQL SERVER ─────────────────────────────────────────────────────────
QUERY = """
SELECT
    conductores_sakk.nombre                                   AS nombre,
    v_logistica_desp_realizados_app.placa                     AS placa,
    documentos.tipo                                           AS tipo,
    tipo_transacciones.descripcion                            AS descripcion,
    documentos.numero                                         AS numero,
    documentos.nit                                            AS nit,
    v_terceros_direcciones.nombres                            AS nombres,
    v_terceros_direcciones.ciudad                             AS ciudad,
    v_terceros_direcciones.dpto                               AS dpto,
    documentos.bodega                                         AS bodega,
    v_logistica_desp_realizados_app.total_trans               AS total_trans,
    v_logistica_desp_realizados_app.peso_total                AS peso_total,
    documentos.fecha_hora                                     AS fecha_hora,
    v_logistica_desp_realizados_app.fec_promesa_entrega       AS fec_promesa_entrega,
    v_logistica_desp_realizados_app.fec_entrega_logistica     AS fec_entrega_logistica,
    v_logistica_desp_realizados_app.diferencia_fecha_horas    AS diferencia_fecha_horas,
    v_logistica_desp_realizados_app.diferencia_fecha_dias     AS diferencia_fecha_dias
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


# ─── CONEXIÓN SQL SERVER ──────────────────────────────────────────────────────
def get_connection():
    if not SQL_SERVER or not SQL_DB:
        raise RuntimeError(
            "SQL_SERVER y SQL_DB deben estar configurados como variables de entorno.\n"
            "Ejemplo:  setx SQL_SERVER \"192.168.1.10\"  y  setx SQL_DB \"SAKK\""
        )
    if SQL_USER:
        cs = (
            f"DRIVER={{ODBC Driver 17 for SQL Server}};"
            f"SERVER={SQL_SERVER};DATABASE={SQL_DB};"
            f"UID={SQL_USER};PWD={SQL_PASS};"
            f"TrustServerCertificate=yes;"
        )
    else:
        cs = (
            f"DRIVER={{ODBC Driver 17 for SQL Server}};"
            f"SERVER={SQL_SERVER};DATABASE={SQL_DB};"
            f"Trusted_Connection=yes;"
            f"TrustServerCertificate=yes;"
        )
    return pyodbc.connect(cs, timeout=30)


def leer_facturas(fecha_ini: str, fecha_fin: str) -> pd.DataFrame:
    log.info("Conectando a SQL Server: %s / %s", SQL_SERVER, SQL_DB)
    conn = get_connection()
    try:
        df = pd.read_sql(QUERY, conn, params=(fecha_ini, fecha_fin))
    finally:
        conn.close()
    log.info("SQL Server devolvió %d filas (rango %s → %s).", len(df), fecha_ini, fecha_fin)
    if df.empty:
        raise RuntimeError("La consulta no devolvió filas para ese rango de fechas.")
    return df


# ─── HELPERS API ──────────────────────────────────────────────────────────────
def obtener_token() -> str:
    r = requests.post(
        f"{URL_BASE}/api/auth/login",
        json={"usuario": GL_USUARIO, "password": GL_CLAVE},
        timeout=20,
    )
    if r.status_code != 200:
        raise RuntimeError(f"Login fallido ({r.status_code}): {r.text}")
    token = r.json().get("token")
    if not token:
        raise RuntimeError(f"Respuesta de login sin token: {r.text}")
    log.info("Token API obtenido OK.")
    return token


def df_a_excel_tmp(df: pd.DataFrame) -> Path:
    tmp = Path(tempfile.mktemp(suffix=".xlsx", dir=CARPETA))
    with pd.ExcelWriter(tmp, engine="openpyxl", datetime_format="yyyy-mm-dd") as xw:
        df.to_excel(xw, sheet_name="Facturas", index=False)
    log.info("Excel temporal creado: %s (%d KB)", tmp.name, tmp.stat().st_size // 1024)
    return tmp


def subir_excel(ruta: Path, token: str) -> dict:
    headers = {"Authorization": f"Bearer {token}"}
    with open(ruta, "rb") as f:
        r = requests.post(
            f"{URL_BASE}/api/admin/upload/facturas",
            headers=headers,
            files={"file": (ruta.name, f,
                            "application/vnd.openxmlformats-officedocument"
                            ".spreadsheetml.sheet")},
            timeout=180,
        )
    if r.status_code != 200:
        raise RuntimeError(f"Error al subir ({r.status_code}): {r.text}")
    return r.json()


# ─── MAIN ────────────────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(description="Sync GestionLogistica desde SQL Server")
    parser.add_argument(
        "--mes", default=None,
        help="Mes a sincronizar en formato YYYY-MM (default: mes actual)"
    )
    parser.add_argument(
        "--forzar", action="store_true",
        help="Ejecutar aunque esté fuera del horario permitido"
    )
    args = parser.parse_args()

    # Verificar horario
    hora = datetime.now().hour
    if not args.forzar and not (HORA_INICIO <= hora < HORA_FIN):
        log.info("Fuera de horario (%02d:xx). Usar --forzar para ignorar el horario.", hora)
        print(f"Fuera de horario ({hora:02d}h). El sync corre entre {HORA_INICIO}:00 y {HORA_FIN}:00.")
        sys.exit(0)

    mes = args.mes or datetime.now().strftime("%Y-%m")
    fecha_ini, fecha_fin = rango_mes(mes)

    print(f"\n{'='*60}")
    print(f"  INVESAKK SAS — Sync GestionLogistica")
    print(f"  Mes: {mes}  |  Rango: {fecha_ini} → {fecha_fin}")
    print(f"  API: {URL_BASE}")
    print(f"{'='*60}\n")

    tmp = None
    try:
        df      = leer_facturas(fecha_ini, fecha_fin)
        token   = obtener_token()
        tmp     = df_a_excel_tmp(df)
        result  = subir_excel(tmp, token)

        log.info("Sync OK — registros: %s | conductores: %s",
                 result.get("registros"), result.get("conductores"))
        print(f"\n  ✓ Sync completado")
        print(f"    Registros cargados : {result.get('registros', '?')}")
        print(f"    Conductores activos: {result.get('conductores', '?')}")

    except Exception as e:
        log.exception("ERROR en sync: %s", e)
        print(f"\n  ✗ ERROR: {e}")
        sys.exit(1)

    finally:
        if tmp and tmp.exists():
            tmp.unlink(missing_ok=True)
            log.info("Excel temporal eliminado.")


if __name__ == "__main__":
    main()
