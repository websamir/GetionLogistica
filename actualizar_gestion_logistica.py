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

Configuración: editar las constantes SQL_CONN, GL_USUARIO y GL_CLAVE
al inicio del archivo antes de ejecutar.
"""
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
URL_BASE   = "https://getionlogistica.onrender.com"
GL_USUARIO = "admin"
GL_CLAVE   = "admin2026"

# Conexión SQL Server (igual que sync_ventas.py — Windows Auth)
SQL_CONN = (
    "DRIVER={ODBC Driver 17 for SQL Server};"
    "SERVER=datos\\bdinvesakk1;DATABASE=INVESAKK;"
    "Trusted_Connection=yes;"
)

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
WITH log_unica AS (
    SELECT tipo, numero, placa, total_trans, peso_total,
           fec_promesa_entrega, fec_entrega_logistica,
           diferencia_fecha_horas, diferencia_fecha_dias,
           ROW_NUMBER() OVER (
               PARTITION BY tipo, numero
               ORDER BY fec_entrega_logistica DESC
           ) AS rn
    FROM v_logistica_desp_realizados_app
),
dir_unica AS (
    SELECT nit, codigo_direccion, nombres, ciudad, dpto,
           ROW_NUMBER() OVER (
               PARTITION BY nit, codigo_direccion
               ORDER BY (SELECT NULL)
           ) AS rn
    FROM v_terceros_direcciones
)
SELECT
    conductores_sakk.nombre                AS nombre,
    log_unica.placa                        AS placa,
    documentos.tipo                        AS tipo,
    tipo_transacciones.descripcion         AS descripcion,
    documentos.numero                      AS numero,
    documentos.nit                         AS nit,
    dir_unica.nombres                      AS nombres,
    dir_unica.ciudad                       AS ciudad,
    dir_unica.dpto                         AS dpto,
    documentos.bodega                      AS bodega,
    log_unica.total_trans                  AS total_trans,
    log_unica.peso_total                   AS peso_total,
    documentos.fecha_hora                  AS fecha_hora,
    log_unica.fec_promesa_entrega          AS fec_promesa_entrega,
    log_unica.fec_entrega_logistica        AS fec_entrega_logistica,
    log_unica.diferencia_fecha_horas       AS diferencia_fecha_horas,
    log_unica.diferencia_fecha_dias        AS diferencia_fecha_dias
FROM documentos
INNER JOIN dir_unica
       ON  documentos.nit              = dir_unica.nit
       AND documentos.codigo_direccion = dir_unica.codigo_direccion
       AND dir_unica.rn = 1
LEFT  JOIN log_unica
       ON  documentos.tipo   = log_unica.tipo
       AND documentos.numero = log_unica.numero
       AND log_unica.rn = 1
INNER JOIN conductores_sakk
       ON  log_unica.placa = conductores_sakk.placa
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
    return pyodbc.connect(SQL_CONN, timeout=30)


# ─── SYNC TRACKET → doc_cumplidos_docuware ───────────────────────────────────
SQL_SYNC_TRACKET = """
WITH entregas AS (
    SELECT  o.externalType,
            o.externalNumber,
            o.scheduledDate,
            o.updatedAt,
            d.name,
            ROW_NUMBER() OVER (
                PARTITION BY o.externalType, o.externalNumber
                ORDER BY r.endAt DESC
            ) AS rn
    FROM    tracket.dbo.Driver  d
    JOIN    tracket.dbo.Route   r ON d.id = r.driverId
    JOIN    tracket.dbo.[Order] o ON r.externalDispatchId = o.externalDispatchId
    WHERE   o.status   = N'DELIVERED'
      AND   o.updatedAt >= ?
)
INSERT INTO dbo.doc_cumplidos_docuware
        (Tipo_Factura, Numero_Factura, fecha_asignacion, fecha_entrega, conductor, placa)
SELECT  e.externalType, e.externalNumber, e.scheduledDate, e.updatedAt, e.name, 'TRACKET'
FROM    entregas e
WHERE   e.rn = 1
  AND   NOT EXISTS (
            SELECT 1
            FROM   dbo.doc_cumplidos_docuware c
            WHERE  c.Tipo_Factura   = e.externalType   COLLATE DATABASE_DEFAULT
              AND  c.Numero_Factura = e.externalNumber COLLATE DATABASE_DEFAULT
        );
"""


SQL_LEER_ENTREGAS_TRACKET = """
    SELECT Tipo_Factura, Numero_Factura, fecha_entrega
    FROM   dbo.doc_cumplidos_docuware
    WHERE  fecha_entrega IS NOT NULL
      AND  fecha_entrega >= ?
"""


def sincronizar_tracket(fecha_ini: str) -> int:
    from datetime import datetime as dt
    desde = dt.strptime(fecha_ini, "%Y-%m-%d")
    conn = get_connection()
    try:
        cursor = conn.cursor()

        log.info("Ejecutando usp_sync_cumplidos_tracket...")
        cursor.execute("EXEC dbo.usp_sync_cumplidos_tracket;")
        conn.commit()
        log.info("usp_sync_cumplidos_tracket completado.")

        log.info("Insertando entregas Tracket -> doc_cumplidos_docuware desde %s...", fecha_ini)
        cursor.execute(SQL_SYNC_TRACKET, (desde,))
        insertados = cursor.rowcount
        conn.commit()
    finally:
        conn.close()
    log.info("Tracket sync OK — %d registros insertados en doc_cumplidos_docuware.", insertados)
    return insertados


def leer_entregas_tracket(fecha_ini: str) -> list:
    """Lee doc_cumplidos_docuware y devuelve lista de {tipo, num, fec_entr}."""
    from datetime import datetime as dt
    conn = get_connection()
    try:
        cursor = conn.cursor()
        desde = dt.strptime(fecha_ini, "%Y-%m-%d")
        cursor.execute(SQL_LEER_ENTREGAS_TRACKET, (desde,))
        entregas = []
        for row in cursor.fetchall():
            tipo     = str(row[0] or '').strip().upper()
            num      = str(row[1] or '').strip()
            fec_entr = row[2]
            if not tipo or not num or not fec_entr:
                continue
            if hasattr(fec_entr, 'strftime'):
                fec_entr = fec_entr.strftime('%Y-%m-%d %H:%M:%S')
            entregas.append({'tipo': tipo, 'num': num, 'fec_entr': str(fec_entr)})
    finally:
        conn.close()
    log.info("doc_cumplidos_docuware: %d entregas leídas desde %s.", len(entregas), fecha_ini)
    if entregas:
        log.info("Muestra entregas Tracket (primeras 3): %s", entregas[:3])
    return entregas


def actualizar_entregas_api(entregas: list, token: str) -> int:
    if not entregas:
        return 0
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    r = requests.post(
        f"{URL_BASE}/api/admin/update/entregas",
        headers=headers,
        json={"entregas": entregas},
        timeout=120,
    )
    if r.status_code != 200:
        raise RuntimeError(f"Error actualizando entregas ({r.status_code}): {r.text}")
    rjson = r.json()
    log.info("Respuesta entregas API: actualizadas=%s, muestra=%s",
             rjson.get('actualizadas'), rjson.get('muestra_entrada'))
    return rjson.get('actualizadas', 0)


def leer_facturas(fecha_ini: str, fecha_fin: str) -> pd.DataFrame:
    from datetime import datetime as dt
    log.info("Conectando a SQL Server...")
    conn = get_connection()
    try:
        cursor = conn.cursor()
        ini = dt.strptime(fecha_ini, "%Y-%m-%d")
        fin = dt.strptime(fecha_fin, "%Y-%m-%d")
        cursor.execute(QUERY, (ini, fin))
        cols = [c[0] for c in cursor.description]
        df   = pd.DataFrame.from_records(cursor.fetchall(), columns=cols)
    finally:
        conn.close()
    antes = len(df)
    # Ordenar: filas con entrega primero para que drop_duplicates conserve la entregada
    df = df.sort_values('fec_entrega_logistica', ascending=False, na_position='last')
    df = df.drop_duplicates(subset=['tipo', 'numero'], keep='first')
    if len(df) < antes:
        log.info("Duplicados eliminados: %d -> %d filas.", antes, len(df))
    log.info("SQL Server devolvio %d filas (rango %s - %s).", len(df), fecha_ini, fecha_fin)
    if df.empty:
        raise RuntimeError("La consulta no devolvio filas para ese rango de fechas.")
    return df


# ─── HELPERS API ──────────────────────────────────────────────────────────────
def obtener_token() -> str:
    import time
    for intento in range(1, 4):
        try:
            log.info("Login API (intento %d/3)...", intento)
            r = requests.post(
                f"{URL_BASE}/api/auth/login",
                json={"usuario": GL_USUARIO, "password": GL_CLAVE},
                timeout=90,
            )
            if r.status_code != 200:
                raise RuntimeError(f"Login fallido ({r.status_code}): {r.text}")
            token = r.json().get("token")
            if not token:
                raise RuntimeError(f"Respuesta de login sin token: {r.text}")
            log.info("Token API obtenido OK.")
            return token
        except requests.exceptions.Timeout:
            if intento == 3:
                raise RuntimeError("API no respondió después de 3 intentos (90s c/u). Render puede estar iniciando.")
            log.warning("Timeout en login, reintentando en 15s...")
            time.sleep(15)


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
    print(f"  Mes: {mes}  |  Rango: {fecha_ini} - {fecha_fin}")
    print(f"  API: {URL_BASE}")
    print(f"{'='*60}\n")

    tmp = None
    try:
        try:
            insertados = sincronizar_tracket(fecha_ini)
            print(f"  OK Tracket sync: {insertados} nuevos registros en doc_cumplidos_docuware")
        except Exception as e_tracket:
            log.warning("Tracket sync omitido (sin permisos o error): %s", e_tracket)
            print(f"  WARN Tracket sync omitido: {e_tracket}")

        df      = leer_facturas(fecha_ini, fecha_fin)
        token   = obtener_token()
        tmp     = df_a_excel_tmp(df)
        result  = subir_excel(tmp, token)

        log.info("Sync OK - registros: %s | conductores: %s",
                 result.get("registros"), result.get("conductores"))
        print(f"\n  OK Sync completado")
        print(f"    Registros cargados : {result.get('registros', '?')}")
        print(f"    Conductores activos: {result.get('conductores', '?')}")

        # Sincronizar fechas de entrega desde doc_cumplidos_docuware (Tracket)
        try:
            entregas = leer_entregas_tracket(fecha_ini)
            if entregas:
                actualizadas = actualizar_entregas_api(entregas, token)
                log.info("Entregas Tracket aplicadas: %d facturas actualizadas.", actualizadas)
                print(f"    Entregas Tracket   : {actualizadas} facturas actualizadas con fec. entrega")
            else:
                log.info("Sin entregas Tracket para aplicar.")
                print(f"    Entregas Tracket   : sin registros en doc_cumplidos_docuware")
        except Exception as e_entr:
            log.warning("Sync entregas Tracket omitido: %s", e_entr)
            print(f"  WARN Entregas Tracket omitidas: {e_entr}")

    except Exception as e:
        log.exception("ERROR en sync: %s", e)
        print(f"\n  ERROR: {e}")
        sys.exit(1)

    finally:
        if tmp and tmp.exists():
            tmp.unlink(missing_ok=True)
            log.info("Excel temporal eliminado.")


if __name__ == "__main__":
    main()
