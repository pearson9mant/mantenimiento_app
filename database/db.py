import os
import time
import sqlite3
from pathlib import Path
from config import DB

try:
    import psycopg2
except Exception:
    psycopg2 = None


ZONA_HORARIA_APP = "Europe/Madrid"
os.environ["TZ"] = ZONA_HORARIA_APP
if hasattr(time, "tzset"):
    time.tzset()


def _es_postgres():
    return bool(os.getenv("DATABASE_URL"))


def _sql(query):
    if _es_postgres():
        return query.replace("?", "%s")
    return query


def _log_db_warning(contexto, error):
    """
    Registra avisos internos de base de datos en los logs.
    No interrumpe el funcionamiento de la aplicación.
    """
    try:
        print(
            f"[DB WARNING] {contexto}: "
            f"{type(error).__name__}: {error}"
        )
    except Exception:
        pass


def conectar():
    database_url = os.getenv("DATABASE_URL")

    if database_url and psycopg2:
        conn = psycopg2.connect(database_url)

        try:
            cursor = conn.cursor()
            cursor.execute("SET TIME ZONE %s", (ZONA_HORARIA_APP,))
            cursor.close()
        except Exception as e:
            _log_db_warning(
                "Configurando zona horaria de PostgreSQL",
                e
            )

        return conn

    Path(DB).parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(
        DB,
        timeout=30,
        check_same_thread=False
    )

    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=30000")
    except Exception as e:
        _log_db_warning(
            "Configurando PRAGMA de SQLite",
            e
        )

    return conn


def _column_exists(cursor, tabla, columna):
    try:
        if _es_postgres():
            cursor.execute("""
                SELECT column_name
                FROM information_schema.columns
                WHERE table_name = %s
                AND column_name = %s
            """, (tabla, columna))

            return cursor.fetchone() is not None

        cursor.execute(f"PRAGMA table_info({tabla})")

        return columna in [fila[1] for fila in cursor.fetchall()]

    except Exception as e:
        _log_db_warning(
            f"Comprobando columna {tabla}.{columna}",
            e
        )
        return False


def _add_column(cursor, tabla, columna, tipo):
    try:
        if _column_exists(cursor, tabla, columna):
            return

        cursor.execute(
            f"ALTER TABLE {tabla} ADD COLUMN {columna} {tipo}"
        )

    except Exception as e:
        _log_db_warning(
            f"Añadiendo columna {tabla}.{columna}",
            e
        )


def crear_indices_rendimiento():
    conn = conectar()
    cursor = conn.cursor()

    indices = [
        # ÓRDENES ACTIVAS
        "CREATE INDEX IF NOT EXISTS idx_ot_estado ON ordenes_trabajo(estado)",
        "CREATE INDEX IF NOT EXISTS idx_ot_operario ON ordenes_trabajo(operario)",
        "CREATE INDEX IF NOT EXISTS idx_ot_centro ON ordenes_trabajo(centro)",
        "CREATE INDEX IF NOT EXISTS idx_ot_fecha ON ordenes_trabajo(fecha_creacion)",
        "CREATE INDEX IF NOT EXISTS idx_ot_origen ON ordenes_trabajo(origen)",
        "CREATE INDEX IF NOT EXISTS idx_ot_centro_fecha ON ordenes_trabajo(centro, fecha_creacion)",
        "CREATE INDEX IF NOT EXISTS idx_ot_operario_estado ON ordenes_trabajo(operario, estado)",
        # NUEVOS
        "CREATE INDEX IF NOT EXISTS idx_ot_numero ON ordenes_trabajo(numero_ot)",
        "CREATE INDEX IF NOT EXISTS idx_ot_centro_estado ON ordenes_trabajo(centro, estado)",

        # HISTÓRICO
        "CREATE INDEX IF NOT EXISTS idx_hist_estado ON historico_ordenes(estado)",
        "CREATE INDEX IF NOT EXISTS idx_hist_operario ON historico_ordenes(operario)",
        "CREATE INDEX IF NOT EXISTS idx_hist_centro ON historico_ordenes(centro)",
        "CREATE INDEX IF NOT EXISTS idx_hist_fecha ON historico_ordenes(fecha_creacion)",
        "CREATE INDEX IF NOT EXISTS idx_hist_origen ON historico_ordenes(origen)",
        "CREATE INDEX IF NOT EXISTS idx_hist_centro_fecha ON historico_ordenes(centro, fecha_creacion)",
        "CREATE INDEX IF NOT EXISTS idx_hist_operario_fecha ON historico_ordenes(operario, fecha_creacion)",
        # NUEVO
        "CREATE INDEX IF NOT EXISTS idx_hist_numero ON historico_ordenes(numero_ot)",
        
        # PREVENTIVO
        "CREATE INDEX IF NOT EXISTS idx_prev_activo ON preventivo_tareas(activo)",
        "CREATE INDEX IF NOT EXISTS idx_prev_centro ON preventivo_tareas(centro)",
        "CREATE INDEX IF NOT EXISTS idx_prev_proxima ON preventivo_tareas(proxima_fecha)",
        "CREATE INDEX IF NOT EXISTS idx_prev_centro_activo ON preventivo_tareas(centro, activo)",

        "CREATE INDEX IF NOT EXISTS idx_prev_reg_tarea ON preventivo_registros(tarea_id)",
        "CREATE INDEX IF NOT EXISTS idx_prev_reg_ot ON preventivo_registros(numero_ot)",

        "CREATE INDEX IF NOT EXISTS idx_prev_check_ot ON preventivo_checklist(numero_ot)",
        "CREATE INDEX IF NOT EXISTS idx_prev_check_tarea ON preventivo_checklist(tarea_id)",

        # INVENTARIO
        "CREATE INDEX IF NOT EXISTS idx_inv_activo ON inventario(activo)",
        "CREATE INDEX IF NOT EXISTS idx_inv_categoria ON inventario(categoria)",
        "CREATE INDEX IF NOT EXISTS idx_inv_codigo ON inventario(codigo)",

        # LEGIONELLA
        "CREATE INDEX IF NOT EXISTS idx_leg_reg_fecha ON legionella_registros(fecha)",
        "CREATE INDEX IF NOT EXISTS idx_leg_reg_punto ON legionella_registros(punto_id)",
        "CREATE INDEX IF NOT EXISTS idx_leg_inc_fecha ON legionella_incidencias(fecha)",
        "CREATE INDEX IF NOT EXISTS idx_leg_puntos_activo ON legionella_puntos(activo)",
        "CREATE INDEX IF NOT EXISTS idx_leg_puntos_centro ON legionella_puntos(centro)",
    ]

    for sql in indices:
        try:
            cursor.execute(sql)
        except Exception as e:
            _log_db_warning(
                f"Creando índice: {sql}",
                e
            )

    conn.commit()
    conn.close()


def inicializar_db():
    conn = conectar()
    cursor = conn.cursor()

    if _es_postgres():
        id_sql = "SERIAL PRIMARY KEY"
        fecha_sql = "TIMESTAMP DEFAULT CURRENT_TIMESTAMP"
        fecha_tipo = "TIMESTAMP"
        real_sql = "REAL"
    else:
        id_sql = "INTEGER PRIMARY KEY AUTOINCREMENT"
        fecha_sql = "DATETIME DEFAULT CURRENT_TIMESTAMP"
        fecha_tipo = "DATETIME"
        real_sql = "REAL"

    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS ordenes_trabajo (
            id {id_sql},
            numero_ot TEXT,
            descripcion TEXT,
            estado TEXT,
            fecha_creacion {fecha_sql},
            centro TEXT,
            edificio TEXT,
            espacio TEXT,
            area TEXT,
            prioridad TEXT,
            operario TEXT,
            origen TEXT,
            solicitante TEXT,
            tipo_solicitante TEXT DEFAULT 'Operarios',
            fecha_origen TEXT,
            tipo_orden TEXT DEFAULT 'Interna',
            empresa_externa TEXT,
            contacto_empresa TEXT,
            telefono_empresa TEXT,
            email_empresa TEXT,
            fecha_programada TEXT,
            fecha_realizacion TEXT,
            coste_estimado {real_sql} DEFAULT 0,
            coste_final {real_sql} DEFAULT 0
        )
    """)

    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS historico_ordenes (
            id {id_sql},
            numero_ot TEXT,
            descripcion TEXT,
            estado TEXT,
            fecha_creacion {fecha_tipo},
            centro TEXT,
            edificio TEXT,
            espacio TEXT,
            area TEXT,
            prioridad TEXT,
            operario TEXT,
            observaciones_cierre TEXT,
            fecha_cierre {fecha_sql},
            origen TEXT,
            solicitante TEXT,
            tipo_solicitante TEXT DEFAULT 'Operarios',
            fecha_origen TEXT,
            tipo_orden TEXT DEFAULT 'Interna',
            empresa_externa TEXT,
            contacto_empresa TEXT,
            telefono_empresa TEXT,
            email_empresa TEXT,
            fecha_programada TEXT,
            fecha_realizacion TEXT,
            coste_estimado {real_sql} DEFAULT 0,
            coste_final {real_sql} DEFAULT 0
        )
    """)

    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS inventario (
            id {id_sql},
            codigo TEXT UNIQUE,
            material TEXT,
            categoria TEXT,
            unidad TEXT,
            stock_actual {real_sql} DEFAULT 0,
            stock_minimo {real_sql} DEFAULT 0,
            centro TEXT,
            edificio TEXT,
            ubicacion TEXT,
            proveedor TEXT,
            observaciones TEXT,
            fecha_alta {fecha_sql}
        )
    """)

    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS movimientos_inventario (
            id {id_sql},
            codigo_material TEXT,
            material TEXT,
            tipo_movimiento TEXT,
            cantidad {real_sql},
            motivo TEXT,
            numero_ot TEXT,
            operario TEXT,
            fecha_movimiento {fecha_sql}
        )
    """)

    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS incidencias_outlook (
            id {id_sql},
            id_outlook TEXT UNIQUE,
            asunto TEXT,
            cuerpo TEXT,
            remitente TEXT,
            fecha TEXT,
            centro TEXT,
            edificio TEXT,
            espacio TEXT,
            prioridad TEXT,
            solicitante TEXT,
            procesado INTEGER DEFAULT 0
        )
    """)

    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS contador_ot (
            id {id_sql},
            centro_codigo TEXT NOT NULL,
            tipo_codigo TEXT NOT NULL,
            ultimo_numero INTEGER NOT NULL DEFAULT 0,
            UNIQUE(centro_codigo, tipo_codigo)
        )
    """)

    # Por si las tablas ya existían antiguas
    _add_column(cursor, "ordenes_trabajo", "solicitante", "TEXT")
    _add_column(cursor, "ordenes_trabajo", "tipo_solicitante", "TEXT DEFAULT 'Operarios'")
    _add_column(cursor, "ordenes_trabajo", "fecha_origen", "TEXT")

    _add_column(cursor, "historico_ordenes", "solicitante", "TEXT")
    _add_column(cursor, "historico_ordenes", "tipo_solicitante", "TEXT DEFAULT 'Operarios'")
    _add_column(cursor, "historico_ordenes", "fecha_origen", "TEXT")

    # -------------------------------
    # TAREAS EXTERNAS / PROVEEDORES
    # -------------------------------
    columnas_externas = [
        ("tipo_orden", "TEXT DEFAULT 'Interna'"),
        ("empresa_externa", "TEXT"),
        ("contacto_empresa", "TEXT"),
        ("telefono_empresa", "TEXT"),
        ("email_empresa", "TEXT"),
        ("fecha_aviso_empresa", "TEXT"),
        ("fecha_realizacion", "TEXT"),
        ("trabajo_a_realizar", "TEXT"),
        ("trabajo_realizado", "TEXT"),
        ("firma_operario", "TEXT"),
        ("fecha_firma_operario", "TEXT"),
        ("coste_estimado", f"{real_sql} DEFAULT 0"),
        ("coste_final", f"{real_sql} DEFAULT 0"),
     ]

    for columna, tipo in columnas_externas:
        _add_column(cursor, "ordenes_trabajo", columna, tipo)
        _add_column(cursor, "historico_ordenes", columna, tipo)
        
    _add_column(cursor, "ordenes_trabajo", "fecha_programada", "TEXT")
    _add_column(cursor, "historico_ordenes", "fecha_programada", "TEXT")

    # PLANIFICACIÓN DE VACACIONES (compatible con OT existentes)
    for tabla in ("ordenes_trabajo", "historico_ordenes"):
        _add_column(cursor, tabla, "periodo_planificacion", "TEXT DEFAULT 'Habitual'")

    for tabla in ("ordenes_trabajo", "historico_ordenes"):
        _add_column(cursor, tabla, "descripcion_original", "TEXT")

    # TRAZABILIDAD DE COMPARTICIÓN DE OT
    _add_column(cursor, "ordenes_trabajo", "fecha_compartida", "TEXT")
    _add_column(cursor, "historico_ordenes", "fecha_compartida", "TEXT")

    try:
        cursor.execute("""
            UPDATE ordenes_trabajo
            SET tipo_orden = 'Interna'
            WHERE tipo_orden IS NULL OR tipo_orden = ''
        """)
    except Exception:
        pass

    try:
        cursor.execute("""
            UPDATE historico_ordenes
            SET tipo_orden = 'Interna'
            WHERE tipo_orden IS NULL OR tipo_orden = ''
        """)
    except Exception:
        pass

    # -------------------------------
    # FOTO INCIDENCIAS
    # -------------------------------
    _add_column(cursor, "ordenes_trabajo", "foto", "TEXT")
    _add_column(cursor, "historico_ordenes", "foto", "TEXT")

    # -------------------------------
    # MIGRACIONES INVENTARIO / COSTES
    # -------------------------------
    _add_column(cursor, "inventario", "precio_unitario", f"{real_sql} DEFAULT 0")
    _add_column(cursor, "inventario", "coste_total", f"{real_sql} DEFAULT 0")
    _add_column(cursor, "inventario", "fecha_compra", "TEXT")
    _add_column(cursor, "inventario", "referencia_factura", "TEXT")
    _add_column(cursor, "inventario", "observaciones_coste", "TEXT")

    # -------------------------------
    # LEGIONELLA
    # -------------------------------
    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS legionella_puntos (
            id {id_sql},
            centro TEXT,
            edificio TEXT,
            instalacion TEXT,
            tipo_punto TEXT,
            nombre_punto TEXT,
            ubicacion TEXT,
            activo INTEGER DEFAULT 1,
            observaciones TEXT
        )
    """)

    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS legionella_tareas (
            id {id_sql},
            punto_id INTEGER,
            tarea TEXT,
            tipo_control TEXT,
            frecuencia TEXT,
            valor_minimo {real_sql},
            valor_maximo {real_sql},
            unidad TEXT,
            ultima_fecha TEXT,
            proxima_fecha TEXT,
            activo INTEGER DEFAULT 1,
            observaciones TEXT
        )
    """)

    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS legionella_registros (
            id {id_sql},
            fecha {fecha_sql},
            centro TEXT,
            edificio TEXT,
            instalacion TEXT,
            punto_id INTEGER,
            tarea_id INTEGER,
            punto TEXT,
            tarea TEXT,
            tipo_control TEXT,
            valor {real_sql},
            valor_2 {real_sql},
            unidad TEXT,
            estado TEXT,
            resultado TEXT,
            operario TEXT,
            observaciones TEXT
        )
    """)

    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS legionella_incidencias (
            id {id_sql},
            fecha_apertura {fecha_sql},
            centro TEXT,
            edificio TEXT,
            punto TEXT,
            tarea TEXT,
            descripcion TEXT,
            estado TEXT DEFAULT 'Abierta',
            prioridad TEXT DEFAULT 'Alta',
            operario TEXT,
            fecha_cierre TEXT,
            observaciones_cierre TEXT
        )
    """)

    # -------------------------------
    # MIGRACIONES LEGIONELLA
    # -------------------------------
    _add_column(cursor, "legionella_registros", "centro", "TEXT")
    _add_column(cursor, "legionella_registros", "edificio", "TEXT")
    _add_column(cursor, "legionella_registros", "instalacion", "TEXT")
    _add_column(cursor, "legionella_registros", "punto_id", "INTEGER")
    _add_column(cursor, "legionella_registros", "tarea_id", "INTEGER")
    _add_column(cursor, "legionella_registros", "punto", "TEXT")
    _add_column(cursor, "legionella_registros", "tarea", "TEXT")
    _add_column(cursor, "legionella_registros", "tipo_control", "TEXT")
    _add_column(cursor, "legionella_registros", "valor", real_sql)
    _add_column(cursor, "legionella_registros", "valor_2", real_sql)
    _add_column(cursor, "legionella_registros", "unidad", "TEXT")
    _add_column(cursor, "legionella_registros", "estado", "TEXT")
    _add_column(cursor, "legionella_registros", "resultado", "TEXT")
    _add_column(cursor, "legionella_registros", "operario", "TEXT")
    _add_column(cursor, "legionella_registros", "observaciones", "TEXT")

    _add_column(cursor, "legionella_incidencias", "centro", "TEXT")
    _add_column(cursor, "legionella_incidencias", "edificio", "TEXT")
    _add_column(cursor, "legionella_incidencias", "punto", "TEXT")
    _add_column(cursor, "legionella_incidencias", "tarea", "TEXT")
    _add_column(cursor, "legionella_incidencias", "descripcion", "TEXT")
    _add_column(cursor, "legionella_incidencias", "estado", "TEXT DEFAULT 'Abierta'")
    _add_column(cursor, "legionella_incidencias", "prioridad", "TEXT DEFAULT 'Alta'")
    _add_column(cursor, "legionella_incidencias", "operario", "TEXT")
    _add_column(cursor, "legionella_incidencias", "fecha_cierre", "TEXT")
    _add_column(cursor, "legionella_incidencias", "observaciones_cierre", "TEXT")

    # -------------------------------
    # MIGRACIONES LEGIONELLA TAREAS / PLANIFICACIÓN
    # -------------------------------
    _add_column(cursor, "legionella_tareas", "centro", "TEXT")
    _add_column(cursor, "legionella_tareas", "edificio", "TEXT")
    _add_column(cursor, "legionella_tareas", "instalacion", "TEXT")
    _add_column(cursor, "legionella_tareas", "punto", "TEXT")
    _add_column(cursor, "legionella_tareas", "operario", "TEXT")
    _add_column(cursor, "legionella_tareas", "frecuencia_dias", "INTEGER DEFAULT 30")
    _add_column(cursor, "legionella_tareas", "fecha_inicio", "TEXT")
    _add_column(cursor, "legionella_tareas", "generar_ot", "INTEGER DEFAULT 1")

    # -------------------------------
    # MIGRACIONES LEGIONELLA PUNTOS
    # -------------------------------
    _add_column(cursor, "legionella_puntos", "centro", "TEXT")
    _add_column(cursor, "legionella_puntos", "edificio", "TEXT")
    _add_column(cursor, "legionella_puntos", "instalacion", "TEXT")
    _add_column(cursor, "legionella_puntos", "tipo_punto", "TEXT")
    _add_column(cursor, "legionella_puntos", "nombre_punto", "TEXT")
    _add_column(cursor, "legionella_puntos", "ubicacion", "TEXT")
    _add_column(cursor, "legionella_puntos", "activo", "INTEGER DEFAULT 1")
    _add_column(cursor, "legionella_puntos", "observaciones", "TEXT")

    # -------------------------------
    # CONFIGURACIÓN UBICACIONES
    # -------------------------------
    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS ubicaciones_personalizadas (
            id {id_sql},
            centro TEXT,
            edificio TEXT,
            espacio TEXT,
            activo INTEGER DEFAULT 1
        )
    """)

    # -------------------------------
    # MANTENIMIENTO PREVENTIVO
    # -------------------------------
    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS preventivo_tareas (
            id {id_sql},
            centro TEXT,
            edificio TEXT,
            espacio TEXT,
            area TEXT,
            tarea TEXT,
            frecuencia TEXT,
            ultima_fecha TEXT,
            proxima_fecha TEXT,
            operario TEXT,
            activo INTEGER DEFAULT 1,
            observaciones TEXT
        )
    """)

    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS preventivo_registros (
            id {id_sql},
            tarea_id INTEGER,
            numero_ot TEXT,
            fecha_generacion {fecha_sql},
            centro TEXT,
            edificio TEXT,
            espacio TEXT,
            area TEXT,
            tarea TEXT,
            frecuencia TEXT,
            operario TEXT,
            estado TEXT DEFAULT 'Generada'
        )
    """)

    _add_column(cursor, "preventivo_tareas", "centro", "TEXT")
    _add_column(cursor, "preventivo_tareas", "edificio", "TEXT")
    _add_column(cursor, "preventivo_tareas", "espacio", "TEXT")
    _add_column(cursor, "preventivo_tareas", "area", "TEXT")
    _add_column(cursor, "preventivo_tareas", "tarea", "TEXT")
    _add_column(cursor, "preventivo_tareas", "frecuencia", "TEXT")
    _add_column(cursor, "preventivo_tareas", "ultima_fecha", "TEXT")
    _add_column(cursor, "preventivo_tareas", "proxima_fecha", "TEXT")
    _add_column(cursor, "preventivo_tareas", "operario", "TEXT")
    _add_column(cursor, "preventivo_tareas", "activo", "INTEGER DEFAULT 1")
    _add_column(cursor, "preventivo_tareas", "observaciones", "TEXT")

    # -------------------------------
    # CHECKLIST PREVENTIVO
    # -------------------------------
    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS preventivo_checklist (
            id {id_sql},
            numero_ot TEXT,
            tarea_id INTEGER,
            item TEXT,
            hecho INTEGER DEFAULT 0,
            fecha_hecho TEXT,
            operario TEXT,
            observaciones TEXT
        )
    """)

    _add_column(cursor, "preventivo_checklist", "numero_ot", "TEXT")
    _add_column(cursor, "preventivo_checklist", "tarea_id", "INTEGER")
    _add_column(cursor, "preventivo_checklist", "item", "TEXT")
    _add_column(cursor, "preventivo_checklist", "hecho", "INTEGER DEFAULT 0")
    _add_column(cursor, "preventivo_checklist", "fecha_hecho", "TEXT")
    _add_column(cursor, "preventivo_checklist", "operario", "TEXT")
    _add_column(cursor, "preventivo_checklist", "observaciones", "TEXT")

    # -------------------------------
    # ESTADO AULAS
    # -------------------------------
    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS estado_aulas (
            id {id_sql},
            centro TEXT,
            edificio TEXT,
            aula TEXT,
            estado_general TEXT,
            estado_pintura TEXT,
            fecha_ultima_pintura TEXT,
            estado_electricidad TEXT,
            estado_iluminacion TEXT,
            estado_climatizacion TEXT,
            estado_fontaneria TEXT,
            estado_mobiliario TEXT,
            observaciones TEXT,
            foto TEXT,
            fecha_revision TEXT,
            revisado_por TEXT
        )
    """)

    _add_column(cursor, "estado_aulas", "centro", "TEXT")
    _add_column(cursor, "estado_aulas", "edificio", "TEXT")
    _add_column(cursor, "estado_aulas", "aula", "TEXT")
    _add_column(cursor, "estado_aulas", "estado_general", "TEXT")
    _add_column(cursor, "estado_aulas", "estado_pintura", "TEXT")
    _add_column(cursor, "estado_aulas", "fecha_ultima_pintura", "TEXT")
    _add_column(cursor, "estado_aulas", "estado_electricidad", "TEXT")
    _add_column(cursor, "estado_aulas", "estado_iluminacion", "TEXT")
    _add_column(cursor, "estado_aulas", "estado_climatizacion", "TEXT")
    _add_column(cursor, "estado_aulas", "estado_fontaneria", "TEXT")
    _add_column(cursor, "estado_aulas", "estado_mobiliario", "TEXT")
    _add_column(cursor, "estado_aulas", "observaciones", "TEXT")
    _add_column(cursor, "estado_aulas", "foto", "TEXT")
    _add_column(cursor, "estado_aulas", "fecha_revision", "TEXT")
    _add_column(cursor, "estado_aulas", "revisado_por", "TEXT")

    conn.commit()
    conn.close()
    crear_indices_rendimiento()
