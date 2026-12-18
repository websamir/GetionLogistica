"""
Gestión Logística — INVESAKK SAS
NIT 802014471-6 · Barranquilla, Colombia
Backend Flask + SQLite
"""
import os, hashlib, uuid
from flask import Flask, request, jsonify, send_from_directory, render_template
from flask_jwt_extended import (
    JWTManager, create_access_token, jwt_required, get_jwt_identity
)
from flask_cors import CORS
from datetime import timedelta, datetime, date

import database as db

FESTIVOS_CO = {
    '2024-01-01','2024-01-08','2024-03-25','2024-03-28','2024-03-29',
    '2024-05-01','2024-05-13','2024-06-03','2024-06-10','2024-07-01',
    '2024-07-20','2024-08-07','2024-08-19','2024-10-14','2024-11-04',
    '2024-11-11','2024-12-08','2024-12-25',
    '2025-01-01','2025-01-06','2025-03-24','2025-04-17','2025-04-18',
    '2025-05-01','2025-06-02','2025-06-23','2025-06-30','2025-07-07',
    '2025-07-20','2025-08-07','2025-08-18','2025-10-13','2025-11-03',
    '2025-11-17','2025-12-08','2025-12-25',
    '2026-01-01','2026-01-05','2026-03-23','2026-04-02','2026-04-03',
    '2026-05-01','2026-05-18','2026-06-08','2026-06-15','2026-06-29',
    '2026-07-20','2026-08-07','2026-08-17','2026-10-12','2026-11-02',
    '2026-11-16','2026-12-08','2026-12-25',
}

def _parse_date(s):
    if not s: return None
    try: return datetime.strptime(str(s)[:10], '%Y-%m-%d').date()
    except: return None

def calc_dias_habiles(d1, d2):
    if not d1 or not d2: return None
    count = 0
    cur = d1
    while cur < d2:
        if cur.weekday() != 6 and cur.strftime('%Y-%m-%d') not in FESTIVOS_CO:
            count += 1
        cur += timedelta(days=1)
    return count
import excel_parser as ep

# ── App ───────────────────────────────────────────────────────
app = Flask(
    __name__,
    template_folder='../frontend',
    static_folder='static'
)
app.config['JWT_SECRET_KEY']          = 'INVESAKK-LogSecretKey-802014471'
app.config['JWT_ACCESS_TOKEN_EXPIRES'] = timedelta(hours=10)
app.config['MAX_CONTENT_LENGTH']       = 32 * 1024 * 1024  # 32 MB

CORS(app, resources={r"/api/*": {"origins": "*"}})
jwt = JWTManager(app)

UPLOAD_DIR = os.path.join(os.path.dirname(__file__), 'uploads')
os.makedirs(UPLOAD_DIR, exist_ok=True)

# ── Inicializar BD ────────────────────────────────────────────
db.init_db()

# ── Helpers ───────────────────────────────────────────────────
def hash_pass(p):
    return hashlib.sha256(p.encode()).hexdigest()


def current_user():
    usuario = get_jwt_identity()
    return db.get_usuario(usuario)


def require_roles(*roles):
    u = current_user()
    if not u or u['role'] not in roles:
        return jsonify(error='Sin permisos'), 403
    return None


# ════════════════════════════════════════════════════════════════
# RUTAS FRONTEND
# ════════════════════════════════════════════════════════════════
@app.route('/')
def index():
    return render_template('index.html')


@app.route('/static/<path:path>')
def serve_static(path):
    return send_from_directory('static', path)


# ════════════════════════════════════════════════════════════════
# AUTH
# ════════════════════════════════════════════════════════════════
@app.route('/api/auth/login', methods=['POST'])
def login():
    data     = request.get_json() or {}
    usuario  = str(data.get('usuario', '')).strip().lower()
    password = str(data.get('password', '')).strip()

    if not usuario or not password:
        return jsonify(error='Usuario y contraseña requeridos'), 400

    try:
        user = db.get_usuario(usuario)
    except Exception as e:
        import traceback
        return jsonify(error='DB error', detail=traceback.format_exc()), 500

    if not user or user['password'] != hash_pass(password):
        return jsonify(error='Credenciales incorrectas'), 401

    token = create_access_token(identity=usuario)
    return jsonify(
        token=token,
        user={
            'usuario':  usuario,
            'nombre':   user['nombre'],
            'cargo':    user['cargo'],
            'role':     user['role'],
            'cond_key': user['cond_key'],
            'sede':     user['sede'],
            'celular':  user['celular'],
        }
    )


@app.route('/api/auth/me')
@jwt_required()
def me():
    user = current_user()
    if not user:
        return jsonify(error='Usuario no encontrado'), 404
    return jsonify(
        usuario=get_jwt_identity(),
        nombre=user['nombre'],
        cargo=user['cargo'],
        role=user['role'],
        cond_key=user['cond_key'],
        sede=user['sede'],
        celular=user['celular'],
    )


# ════════════════════════════════════════════════════════════════
# CONDUCTORES
# ════════════════════════════════════════════════════════════════
@app.route('/api/conductores')
@jwt_required()
def get_conductores():
    return jsonify(db.get_conductores())


@app.route('/api/conductores/<string:clave>', methods=['PATCH'])
@jwt_required()
def patch_conductor(clave):
    err = require_roles('admin')
    if err:
        return err
    data = request.get_json() or {}
    if 'nombre' in data:
        db.update_conductor_nombre(clave, str(data['nombre']).strip())
    return jsonify(ok=True)


# ════════════════════════════════════════════════════════════════
# STATS CALCULADAS DESDE FACTURAS (por mes)
# ════════════════════════════════════════════════════════════════
@app.route('/api/stats')
@jwt_required()
def get_stats():
    mes = request.args.get('mes', '')   # YYYY-MM; '' = todos

    conn = db.get_db()

    # Esquema de bono en SQL (días → valor)
    bono_sql = """
        CASE
            WHEN es_mt = 1 OR fec_entr IS NULL THEN 0
            WHEN dif_dias <= 0  THEN  6000
            WHEN dif_dias <= 1  THEN  6000
            WHEN dif_dias <= 2  THEN  5000
            WHEN dif_dias <= 5  THEN  4000
            WHEN dif_dias <= 10 THEN  -2000
            WHEN dif_dias <= 20 THEN  -4000
            ELSE -8000
        END
    """

    if mes:
        if db.USING_PG:
            mes_filter = "AND (to_char(fec_fact,'YYYY-MM') = %s OR to_char(fec_entr,'YYYY-MM') = %s)"
            params = [mes, mes]
        else:
            mes_filter = "AND (fec_fact LIKE ? OR fec_entr LIKE ?)"
            params = [mes + '%', mes + '%']
    else:
        mes_filter = ""
        params = []

    sql = f"""
        SELECT
            cond_key,
            COUNT(*) AS total,
            SUM(CASE WHEN es_mt = 0 THEN 1 ELSE 0 END) AS pedidos,
            SUM(CASE WHEN es_mt = 1 THEN 1 ELSE 0 END) AS notas_traslado,
            SUM(CASE WHEN fec_entr IS NOT NULL AND es_mt = 0 THEN 1 ELSE 0 END) AS entregadas,
            SUM(CASE WHEN fec_entr IS NULL AND es_mt = 0 THEN 1 ELSE 0 END) AS pendientes,
            SUM(CASE WHEN fec_entr IS NOT NULL AND es_mt = 0 AND dif_dias <= 5 THEN 1 ELSE 0 END) AS a_tiempo,
            SUM(CASE WHEN fec_entr IS NOT NULL AND es_mt = 0 AND dif_dias <= 1 THEN 1 ELSE 0 END) AS h24,
            SUM(CASE WHEN fec_entr IS NOT NULL AND es_mt = 0 AND dif_dias <= 2 THEN 1 ELSE 0 END) AS d2,
            SUM(CASE WHEN es_mt = 0 THEN COALESCE(peso, 0) ELSE 0 END) AS peso_total,
            SUM({bono_sql}) AS bono_c,
            SUM({bono_sql}) / 2.0 AS bono_a
        FROM facturas
        WHERE (status IS NULL OR status = 'activo') {mes_filter}
        GROUP BY cond_key
    """
    rows = db.fetchall(conn, sql, params)

    # Pendientes SIN_ASIGNAR: mismo filtro de mes que el resto de conductores
    if mes:
        if db.USING_PG:
            sin_asignar_sql = """
                SELECT COUNT(*) AS total FROM facturas
                WHERE cond_key = 'SIN_ASIGNAR' AND fec_entr IS NULL AND es_mt = 0
                  AND (status IS NULL OR status = 'activo')
                  AND to_char(fec_fact,'YYYY-MM') = %s
            """
            sin_asignar_params = [mes]
        else:
            sin_asignar_sql = """
                SELECT COUNT(*) AS total FROM facturas
                WHERE cond_key = 'SIN_ASIGNAR' AND fec_entr IS NULL AND es_mt = 0
                  AND (status IS NULL OR status = 'activo')
                  AND fec_fact LIKE ?
            """
            sin_asignar_params = [mes + '%']
    else:
        sin_asignar_sql = """
            SELECT COUNT(*) AS total FROM facturas
            WHERE cond_key = 'SIN_ASIGNAR' AND fec_entr IS NULL AND es_mt = 0
              AND (status IS NULL OR status = 'activo')
        """
        sin_asignar_params = []
    sin_asignar_row = db.fetchall(conn, sin_asignar_sql, sin_asignar_params)
    total_pend_sin_asignar = (sin_asignar_row[0]['total'] if sin_asignar_row else 0) or 0

    db.close(conn)

    stats = {}
    for r in rows:
        if r['cond_key'] == 'SIN_ASIGNAR':
            continue
        ped = r['pedidos'] or 0
        ent = r['entregadas'] or 0
        pct_tiempo = round(r['a_tiempo'] / ent * 100) if ent > 0 else 0
        stats[r['cond_key']] = {
            'cond_key':       r['cond_key'],
            'total':          r['total'],
            'pedidos':        ped,
            'notas_traslado': r['notas_traslado'],
            'entregadas':     ent,
            'pendientes':     r['pendientes'],
            'a_tiempo':       r['a_tiempo'],
            'pct_tiempo':     pct_tiempo,
            'h24':            r['h24'],
            'd2':             r['d2'],
            'peso_total':     round(float(r['peso_total'] or 0), 1),
            'bono_c':         round(r['bono_c'] or 0),
            'bono_a':         round(r['bono_a'] or 0),
        }

    stats['_sin_asignar'] = {'pendientes': total_pend_sin_asignar}
    return jsonify(stats)


# ════════════════════════════════════════════════════════════════
# FACTURAS
# ════════════════════════════════════════════════════════════════
@app.route('/api/facturas')
@jwt_required()
def get_facturas():
    user     = current_user()
    mes      = request.args.get('mes')       # YYYY-MM
    cond_key = request.args.get('conductor') # ROA | MARTINEZ | …

    # Conductor solo ve sus propias facturas
    if user['role'] in ('conductor', 'ayudante'):
        cond_key = user['cond_key']

    facturas = db.get_facturas(cond_key=cond_key, mes=mes)
    meses    = db.get_meses_disponibles(cond_key=cond_key if user['role'] in ('conductor','ayudante') else None)
    return jsonify(facturas=facturas, meses=meses)


@app.route('/api/facturas/pendientes')
@jwt_required()
def get_facturas_pendientes():
    err = require_roles('admin', 'jefe')
    if err:
        return err
    mes = request.args.get('mes')
    activas, inactivas = db.get_facturas_pendientes(mes=mes)
    return jsonify(pendientes=activas, inactivas=inactivas)


@app.route('/api/facturas/<int:factura_id>/status', methods=['PATCH'])
@jwt_required()
def toggle_factura_status(factura_id):
    err = require_roles('admin', 'jefe')
    if err:
        return err
    nuevo = db.toggle_factura_status(factura_id)
    if nuevo is None:
        return jsonify(error='Factura no encontrada'), 404
    return jsonify(id=factura_id, status=nuevo)


# ════════════════════════════════════════════════════════════════
# BODEGAS VIRTUALES (50–70)
# ════════════════════════════════════════════════════════════════
@app.route('/api/stats/bodegas-virtuales')
@jwt_required()
def get_bodegas_virtuales():
    mes = request.args.get('mes', '')
    conn = db.get_db()

    if mes:
        if db.USING_PG:
            mes_filter = "AND (to_char(fec_fact,'YYYY-MM') = %s OR to_char(fec_entr,'YYYY-MM') = %s)"
            params = [mes, mes]
        else:
            mes_filter = "AND (fec_fact LIKE ? OR fec_entr LIKE ?)"
            params = [mes + '%', mes + '%']
    else:
        mes_filter = ""
        params = []

    sql = f"""
        SELECT bodega, fec_fact, fec_entr, es_mt
        FROM facturas
        WHERE bodega ~ '^[0-9]+$'
          AND CAST(bodega AS INTEGER) BETWEEN 50 AND 70
          {mes_filter}
    """ if db.USING_PG else f"""
        SELECT bodega, fec_fact, fec_entr, es_mt
        FROM facturas
        WHERE bodega GLOB '[0-9]*'
          AND CAST(bodega AS INTEGER) BETWEEN 50 AND 70
          {mes_filter}
    """

    rows = db.fetchall(conn, sql, params)
    db.close(conn)

    from collections import defaultdict
    agg = defaultdict(lambda: {'entregadas': 0, 'pendientes': 0, 'tarde': 0, 'total': 0})
    for r in rows:
        bk = str(r.get('bodega', ''))
        agg[bk]['total'] += 1
        if r.get('es_mt'):
            continue
        entr = r.get('fec_entr')
        if entr:
            agg[bk]['entregadas'] += 1
            dh = calc_dias_habiles(_parse_date(r.get('fec_fact')), _parse_date(entr))
            if dh is not None and dh > 8:
                agg[bk]['tarde'] += 1
        else:
            agg[bk]['pendientes'] += 1

    result = [{'bodega': bk, **vals}
              for bk, vals in sorted(agg.items(), key=lambda x: int(x[0]) if x[0].isdigit() else 0)]
    return jsonify(result)


# ════════════════════════════════════════════════════════════════
# ADMIN — USUARIOS
# ════════════════════════════════════════════════════════════════
@app.route('/api/admin/usuarios', methods=['GET'])
@jwt_required()
def list_usuarios():
    err = require_roles('admin')
    if err:
        return err
    return jsonify(db.get_usuarios())


@app.route('/api/admin/usuarios', methods=['POST'])
@jwt_required()
def create_usuario():
    err = require_roles('admin')
    if err:
        return err
    data = request.get_json() or {}
    usuario  = str(data.get('usuario', '')).strip().lower()
    password = str(data.get('password', '')).strip()
    role     = str(data.get('role', 'conductor')).strip()
    cond_key = data.get('cond_key') or None
    nombre   = str(data.get('nombre', '')).strip()
    cargo    = str(data.get('cargo', '')).strip()
    sede     = str(data.get('sede', 'Barranquilla')).strip()
    celular  = str(data.get('celular', '')).strip()

    if not usuario or not password:
        return jsonify(error='usuario y password requeridos'), 400

    db.upsert_usuario(usuario, hashlib.sha256(password.encode()).hexdigest(),
                      role, cond_key, nombre, cargo, sede, celular)
    return jsonify(ok=True, usuario=usuario)


@app.route('/api/admin/usuarios/<string:usuario>', methods=['DELETE'])
@jwt_required()
def remove_usuario(usuario):
    err = require_roles('admin')
    if err:
        return err
    if usuario == 'admin':
        return jsonify(error='No se puede eliminar el admin'), 400
    db.delete_usuario(usuario)
    return jsonify(ok=True)


# ════════════════════════════════════════════════════════════════
# CONFIG
# ════════════════════════════════════════════════════════════════
@app.route('/api/config')
@jwt_required()
def get_config():
    return jsonify({
        'last_upload_facturas': db.get_config('last_upload_facturas') or ''
    })


# ════════════════════════════════════════════════════════════════
# GPS
# ════════════════════════════════════════════════════════════════
@app.route('/api/gps')
@jwt_required()
def get_gps():
    return jsonify(db.get_gps())


# ════════════════════════════════════════════════════════════════
# BODEGAS
# ════════════════════════════════════════════════════════════════
@app.route('/api/bodegas')
@jwt_required()
def get_bodegas():
    return jsonify(db.get_bodegas())


# ════════════════════════════════════════════════════════════════
# ADMIN — CARGA DE DATOS
# ════════════════════════════════════════════════════════════════
@app.route('/api/admin/upload/<tipo>', methods=['POST'])
@jwt_required()
def upload(tipo):
    err = require_roles('admin', 'jefe')
    if err:
        return err

    if tipo not in ('facturas', 'conductores', 'gps', 'bodegas'):
        return jsonify(error='Tipo no válido'), 400

    if 'file' not in request.files:
        return jsonify(error='No se recibió archivo'), 400

    file = request.files['file']
    if not file.filename.lower().endswith(('.xlsx', '.xls')):
        return jsonify(error='Solo se aceptan archivos .xlsx / .xls'), 400

    # Guardar temporalmente
    tmp_name = f"{uuid.uuid4()}_{file.filename}"
    tmp_path = os.path.join(UPLOAD_DIR, tmp_name)
    file.save(tmp_path)

    try:
        rows, parse_err = ep.parse_excel(tmp_path, tipo)
    finally:
        try:
            os.remove(tmp_path)
        except OSError:
            pass

    if parse_err:
        return jsonify(error=parse_err), 422

    if not rows:
        return jsonify(error='El archivo no contiene datos reconocibles'), 422

    # Guardar en BD
    if tipo == 'facturas':
        affected_keys = list({r['cond_key'] for r in rows})
        db.replace_facturas(affected_keys, rows)
        return jsonify(ok=True, registros=len(rows), conductores=affected_keys)

    elif tipo == 'conductores':
        db.replace_conductores(rows)
        return jsonify(ok=True, registros=len(rows))

    elif tipo == 'gps':
        db.replace_gps(rows)
        return jsonify(ok=True, registros=len(rows))

    elif tipo == 'bodegas':
        db.replace_bodegas(rows)
        return jsonify(ok=True, registros=len(rows))


# ════════════════════════════════════════════════════════════════
# ADMIN — ACTUALIZAR ENTREGAS DESDE TRACKET
# ════════════════════════════════════════════════════════════════
@app.route('/api/admin/update/entregas', methods=['POST'])
@jwt_required()
def update_entregas():
    err = require_roles('admin')
    if err:
        return err
    data = request.get_json() or {}
    rows = data.get('entregas', [])
    if not rows:
        return jsonify(ok=True, actualizadas=0)
    muestra = rows[:3]
    actualizadas = db.update_fec_entr_batch(rows)
    return jsonify(ok=True, actualizadas=actualizadas, muestra_entrada=muestra)


@app.route('/api/admin/debug/sin_asignar', methods=['GET'])
@jwt_required()
def debug_sin_asignar():
    err = require_roles('admin')
    if err:
        return err
    conn = db.get_db()
    rows = db.fetchall(conn,
        "SELECT tipo, num, fec_fact, cliente, fec_entr FROM facturas WHERE cond_key = 'SIN_ASIGNAR' LIMIT 15",
        [])
    db.close(conn)
    return jsonify(rows)


# ════════════════════════════════════════════════════════════════
# ADMIN — PREVIEW (primeras 10 filas sin guardar)
# ════════════════════════════════════════════════════════════════
@app.route('/api/admin/preview/<tipo>', methods=['POST'])
@jwt_required()
def preview(tipo):
    err = require_roles('admin', 'jefe')
    if err:
        return err

    if 'file' not in request.files:
        return jsonify(error='No se recibió archivo'), 400

    file     = request.files['file']
    tmp_name = f"{uuid.uuid4()}_{file.filename}"
    tmp_path = os.path.join(UPLOAD_DIR, tmp_name)
    file.save(tmp_path)

    try:
        rows, parse_err = ep.parse_excel(tmp_path, tipo)
    finally:
        try:
            os.remove(tmp_path)
        except OSError:
            pass

    if parse_err:
        return jsonify(error=parse_err), 422

    return jsonify(total=len(rows), preview=rows[:10])


# ════════════════════════════════════════════════════════════════
if __name__ == '__main__':
    print("=" * 55)
    print("  INVESAKK SAS — Gestión Logística")
    print("  NIT 802014471-6 · Barranquilla, Colombia")
    print("=" * 55)
    print("  URL: http://localhost:5000")
    print("  Admin:  admin / admin2026")
    print("  Jefe:   jefe.logistica / jefe2026")
    print("=" * 55)
    app.run(debug=True, host='0.0.0.0', port=5000)
