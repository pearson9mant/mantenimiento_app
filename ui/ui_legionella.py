import os
import streamlit as st
import pandas as pd
from datetime import date, datetime, timedelta
from pathlib import Path
from io import BytesIO

from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.pagesizes import A4

from database.db import conectar, _sql
from modules.ordenes import obtener_siguiente_numero_ot, crear_orden
from modules.inteligencia_legionella import construir_panel_sanitario_legionella
from modules.informes.informe_legionella import generar_informe_legionella
from modules.espacios import (
    obtener_plantas_espacios,
    crear_espacio,
)


OPERARIOS = ["J.A. Almeda", "Abel Vasquez", "Luis Lozano", "Otro"]


_ESTRUCTURA_UI_LEGIONELLA_ASEGURADA = False


CENTROS = {
    "Pearson 22": {
        "Edif. Infantil/Primaria": [
            ("ACS", "Acumulador ACS 800L", "acumulador", "Cuarto técnico"),
            ("ACS", "Retorno ACS", "retorno", "Cuarto técnico"),
            ("AFCH", "Grifo representativo", "grifo", "Edificio Infantil/Primaria"),
        ],
        "Edif. Llar (Anexo)": [
            ("ACS", "Depósito ACS 1000L", "acumulador", "Sala técnica"),
            ("Solar", "Depósito solar 1", "acumulador_solar", "Sala técnica"),
            ("Solar", "Depósito solar 2", "acumulador_solar", "Sala técnica"),
            ("ACS", "Duchas", "ducha", "Vestuario"),
            ("AFCH", "Grifo representativo", "grifo", "Llar"),
        ],
    },

    "Pearson 9": {
        "Anexos": [
            ("ACS", "Acumulador ACS Principal", "acumulador", "Sala calderas"),
            ("ACS", "Retorno ACS Principal", "retorno", "Sala calderas"),
        ],
        "Edif. A": [
            ("AFCH", "Grifo representativo", "grifo", "Edif. A"),
        ],
        "Edif. B": [
            ("AFCH", "Grifo representativo", "grifo", "Edif. B"),
        ],
        "Edif. C": [
            ("AFCH", "Grifo representativo", "grifo", "Edif. C"),
        ],
        "Entrada general": [
            (
                "AFCH",
                "Entrada general AFS",
                "grifo",
                "Justo después del contador general de agua",
            ),
        ],
    },
}


def _edificio_catalogo_legionella(edificio):
    equivalencias = {
        "Edif. Infantil/Primaria": "Infantil/Primaria",
        "Edif. Llar (Anexo)": "Llar",
        "Edif. A": "Edificio A",
        "Edif. B": "Edificio B",
        "Edif. C": "Edificio C",
        "Anexo Servicios": "Anexos",
    }

    return equivalencias.get(
        str(edificio or "").strip(),
        str(edificio or "").strip(),
    )


def obtener_plantas_legionella(centro, edificio):
    centro = str(centro or "").strip()
    edificio = str(edificio or "").strip()

    edificio_catalogo = _edificio_catalogo_legionella(
        edificio
    )

    try:
        plantas = obtener_plantas_espacios(
            centro,
            edificio_catalogo,
        )
    except Exception:
        plantas = []

    return [
        str(planta).strip()
        for planta in plantas or []
        if str(planta or "").strip()
    ]



def sincronizar_puntos_anexo_p9_catalogo():
    """
    Normaliza los puntos activos de Legionella del Anexo Servicios de Pearson 9.

    - Mantiene el nombre real del punto como espacio del catálogo central.
    - Convierte ubicaciones antiguas (Taller, Sala calderas, Vestuarios...)
      a Pearson 9 · Anexo Servicios · <zona>.
    - Actualiza la planificación ligada por punto_id.
    - No modifica históricos ni OT ya creadas.
    """
    zonas = [
        "Taller",
        "Vestuarios chicas",
        "Sala calderas",
        "Vestuarios chicos",
    ]

    df = leer_df("""
        SELECT id, centro, edificio, planta, nombre_punto, tipo_punto
        FROM legionella_puntos
        WHERE centro = ?
          AND activo = 1
        ORDER BY id
    """, ("Pearson 9",))

    if df.empty:
        return 0, 0, 0

    normalizados = 0
    espacios_creados = 0
    espacios_existentes = 0

    for _, fila in df.iterrows():
        punto_id = int(fila["id"])
        edificio_actual = str(fila.get("edificio") or "").strip()
        planta_actual = str(fila.get("planta") or "").strip()
        nombre_punto = str(fila.get("nombre_punto") or "").strip()

        if not nombre_punto:
            continue

        zona = ""

        # Ubicaciones antiguas donde el propio edificio era la zona.
        for candidata in zonas:
            if edificio_actual.lower() == candidata.lower():
                zona = candidata
                break

        # Ubicación ya normalizada: Anexo Servicios + planta/zona.
        if not zona and edificio_actual == "Anexo Servicios":
            for candidata in zonas:
                if planta_actual.lower() == candidata.lower():
                    zona = candidata
                    break

        # Compatibilidad con valores antiguos tipo "Exterior/Taller".
        if not zona:
            texto_planta = planta_actual.lower()
            for candidata in zonas:
                if candidata.lower() in texto_planta:
                    zona = candidata
                    break

        if not zona:
            continue

        if (
            edificio_actual != "Anexo Servicios"
            or planta_actual != zona
        ):
            ejecutar("""
                UPDATE legionella_puntos
                SET edificio = ?,
                    planta = ?
                WHERE id = ?
            """, (
                "Anexo Servicios",
                zona,
                punto_id,
            ))

            ejecutar("""
                UPDATE legionella_tareas
                SET edificio = ?,
                    planta = ?,
                    punto = ?
                WHERE punto_id = ?
            """, (
                "Anexo Servicios",
                zona,
                nombre_punto,
                punto_id,
            ))

            normalizados += 1

        creado = crear_espacio(
            centro="Pearson 9",
            edificio="Anexo Servicios",
            planta=zona,
            espacio=nombre_punto,
            tipo="Punto Legionella",
            qr_habilitado=0,
        )

        if creado:
            # crear_espacio devuelve True tanto al crear como al reactivar/actualizar;
            # contamos por separado verificando si ya existía antes.
            df_espacio = leer_df("""
                SELECT COUNT(*) AS total
                FROM espacios
                WHERE centro = ?
                  AND edificio = ?
                  AND planta = ?
                  AND espacio = ?
                  AND activo = 1
            """, (
                "Pearson 9",
                "Anexo Servicios",
                zona,
                nombre_punto,
            ))

            if not df_espacio.empty and int(df_espacio.iloc[0]["total"] or 0) > 0:
                espacios_creados += 1
            else:
                espacios_existentes += 1

    st.cache_data.clear()
    return normalizados, espacios_creados, espacios_existentes


def adaptar_sql(sql):
    if os.getenv("DATABASE_URL"):
        return sql.replace("?", "%s")
    return sql


def ejecutar(sql, params=()):
    conn = conectar()
    cur = conn.cursor()
    try:
        cur.execute(adaptar_sql(sql), params)
        conn.commit()
        st.cache_data.clear()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()



def leer_df(sql, params=()):
    conn = conectar()
    try:
        df = pd.read_sql_query(adaptar_sql(sql), conn, params=params)
    finally:
        conn.close()
    return df
def asegurar_tabla_informes_legionella():
    if os.getenv("DATABASE_URL"):
        ejecutar("""
            CREATE TABLE IF NOT EXISTS legionella_informes (
                id SERIAL PRIMARY KEY,
                tipo_informe TEXT,
                empresa TEXT,
                centro TEXT,
                edificio TEXT,
                instalacion TEXT,
                punto TEXT,
                fecha_actuacion TEXT,
                fecha_informe TEXT,
                resultado TEXT,
                numero_informe TEXT,
                pdf TEXT,
                pdf_nombre TEXT,
                pdf_data BYTEA,
                proxima_fecha TEXT,
                observaciones TEXT
            )
        """)
    else:
        ejecutar("""
            CREATE TABLE IF NOT EXISTS legionella_informes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tipo_informe TEXT,
                empresa TEXT,
                centro TEXT,
                edificio TEXT,
                instalacion TEXT,
                punto TEXT,
                fecha_actuacion TEXT,
                fecha_informe TEXT,
                resultado TEXT,
                numero_informe TEXT,
                pdf TEXT,
                pdf_nombre TEXT,
                pdf_data BLOB,
                proxima_fecha TEXT,
                observaciones TEXT
            )
        """)
def asegurar_columnas_planificacion_legionella():
    columnas = [
        ("punto_id", "INTEGER"),
        ("tarea", "TEXT"),
        ("tipo_control", "TEXT"),
        ("frecuencia", "TEXT"),
        ("valor_minimo", "REAL"),
        ("valor_maximo", "REAL"),
        ("unidad", "TEXT"),
        ("ultima_fecha", "TEXT"),
        ("proxima_fecha", "TEXT"),
        ("activo", "INTEGER DEFAULT 1"),
        ("observaciones", "TEXT"),
        ("centro", "TEXT"),
        ("edificio", "TEXT"),
        ("planta", "TEXT DEFAULT ''"),
        ("instalacion", "TEXT"),
        ("punto", "TEXT"),
        ("operario", "TEXT"),
        ("frecuencia_dias", "INTEGER DEFAULT 30"),
        ("fecha_inicio", "TEXT"),
        ("generar_ot", "INTEGER DEFAULT 1"),
        ("consigna_minima", "REAL DEFAULT 60"),
        ("controla_consigna", "INTEGER DEFAULT 1"),
        ("tipo_planificacion", "TEXT DEFAULT 'Automática'"),
    ]

    for columna, tipo in columnas:
        try:
            ejecutar(f"ALTER TABLE legionella_tareas ADD COLUMN {columna} {tipo}")
        except Exception:
            pass

def asegurar_columnas_planta_legionella():
    cambios = [
        ("legionella_puntos", "planta", "TEXT DEFAULT ''"),
        ("legionella_registros", "planta", "TEXT DEFAULT ''"),
        ("legionella_incidencias", "planta", "TEXT DEFAULT ''"),
        ("legionella_correctivos_checklist", "planta", "TEXT DEFAULT ''"),
    ]

    for tabla, columna, tipo in cambios:
        try:
            ejecutar(
                f"ALTER TABLE {tabla} "
                f"ADD COLUMN {columna} {tipo}"
            )
        except Exception:
            pass


def asegurar_columnas_clasificacion_legionella():
    try:
        ejecutar("""
            ALTER TABLE legionella_puntos
            ADD COLUMN categoria_panel TEXT
        """)
    except Exception:
        pass

    try:
        ejecutar("""
            ALTER TABLE legionella_puntos
            ADD COLUMN subcategoria_panel TEXT
        """)
    except Exception:
        pass

    try:
        ejecutar("""
            ALTER TABLE legionella_puntos
            ADD COLUMN codigo_panel TEXT
        """)
    except Exception:
        pass

def asegurar_columna_foto_legionella():
    try:
        ejecutar("""
            ALTER TABLE legionella_registros
            ADD COLUMN foto TEXT
        """)
    except Exception:
        pass
        
def asegurar_columna_valor3_legionella():
    try:
        ejecutar("""
            ALTER TABLE legionella_registros
            ADD COLUMN valor_3 REAL
        """)
    except Exception:
        pass


def asegurar_columna_valor4_legionella():
    try:
        ejecutar("""
            ALTER TABLE legionella_registros
            ADD COLUMN valor_4 REAL
        """)
    except Exception:
        pass

def asegurar_tabla_correctivos_legionella():
    if os.getenv("DATABASE_URL"):
        ejecutar("""
            CREATE TABLE IF NOT EXISTS legionella_correctivos_checklist (
                id SERIAL PRIMARY KEY,
                numero_ot TEXT,
                centro TEXT,
                edificio TEXT,
                planta TEXT,
                punto TEXT,
                tarea TEXT,
                revisar_consigna INTEGER DEFAULT 0,
                revisar_termostato INTEGER DEFAULT 0,
                revisar_caldera INTEGER DEFAULT 0,
                revisar_resistencia INTEGER DEFAULT 0,
                revisar_recirculacion INTEGER DEFAULT 0,
                revisar_bomba INTEGER DEFAULT 0,
                purgar_aire INTEGER DEFAULT 0,
                esperar_recuperacion INTEGER DEFAULT 0,
                nueva_medicion INTEGER DEFAULT 0,
                causa_detectada TEXT,
                temperatura_final REAL,
                empresa_externa TEXT,
                observaciones TEXT,
                fecha_actualizacion TEXT
            )
        """)
    else:
        ejecutar("""
            CREATE TABLE IF NOT EXISTS legionella_correctivos_checklist (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                numero_ot TEXT,
                centro TEXT,
                edificio TEXT,
                planta TEXT,
                punto TEXT,
                tarea TEXT,
                revisar_consigna INTEGER DEFAULT 0,
                revisar_termostato INTEGER DEFAULT 0,
                revisar_caldera INTEGER DEFAULT 0,
                revisar_resistencia INTEGER DEFAULT 0,
                revisar_recirculacion INTEGER DEFAULT 0,
                revisar_bomba INTEGER DEFAULT 0,
                purgar_aire INTEGER DEFAULT 0,
                esperar_recuperacion INTEGER DEFAULT 0,
                nueva_medicion INTEGER DEFAULT 0,
                causa_detectada TEXT,
                temperatura_final REAL,
                empresa_externa TEXT,
                observaciones TEXT,
                fecha_actualizacion TEXT
            )
        """)

def obtener_checklist_correctivo_legionella(numero_ot):
    df = leer_df("""
        SELECT *
        FROM legionella_correctivos_checklist
        WHERE numero_ot = ?
        ORDER BY id DESC
        LIMIT 1
    """, (numero_ot,))

    if df.empty:
        return None

    return df.iloc[0].to_dict()


def guardar_checklist_correctivo_legionella(
    numero_ot,
    centro,
    edificio,
    punto,
    tarea,
    datos,
    planta="",
):
    existente = obtener_checklist_correctivo_legionella(numero_ot)

    if existente is None:
        ejecutar("""
            INSERT INTO legionella_correctivos_checklist
            (
                numero_ot, centro, edificio, planta, punto, tarea,
                revisar_consigna, revisar_termostato, revisar_caldera,
                revisar_resistencia, revisar_recirculacion, revisar_bomba,
                purgar_aire, esperar_recuperacion, nueva_medicion,
                causa_detectada, temperatura_final, empresa_externa,
                observaciones, fecha_actualizacion
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            numero_ot, centro, edificio, planta, punto, tarea,
            datos["revisar_consigna"],
            datos["revisar_termostato"],
            datos["revisar_caldera"],
            datos["revisar_resistencia"],
            datos["revisar_recirculacion"],
            datos["revisar_bomba"],
            datos["purgar_aire"],
            datos["esperar_recuperacion"],
            datos["nueva_medicion"],
            datos["causa_detectada"],
            datos["temperatura_final"],
            datos["empresa_externa"],
            datos["observaciones"],
            datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        ))
    else:
        ejecutar("""
            UPDATE legionella_correctivos_checklist
            SET planta = ?,
                revisar_consigna = ?,
                revisar_termostato = ?,
                revisar_caldera = ?,
                revisar_resistencia = ?,
                revisar_recirculacion = ?,
                revisar_bomba = ?,
                purgar_aire = ?,
                esperar_recuperacion = ?,
                nueva_medicion = ?,
                causa_detectada = ?,
                temperatura_final = ?,
                empresa_externa = ?,
                observaciones = ?,
                fecha_actualizacion = ?
            WHERE numero_ot = ?
        """, (
            planta,
            datos["revisar_consigna"],
            datos["revisar_termostato"],
            datos["revisar_caldera"],
            datos["revisar_resistencia"],
            datos["revisar_recirculacion"],
            datos["revisar_bomba"],
            datos["purgar_aire"],
            datos["esperar_recuperacion"],
            datos["nueva_medicion"],
            datos["causa_detectada"],
            datos["temperatura_final"],
            datos["empresa_externa"],
            datos["observaciones"],
            datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            numero_ot
        ))


def borrar_checklist_correctivo_legionella(numero_ot):
    ejecutar("""
        DELETE FROM legionella_correctivos_checklist
        WHERE numero_ot = ?
    """, (numero_ot,))

def limpiar_registros_invalidos_legionella():
    conn = conectar()
    cur = conn.cursor()

    try:
        cur.execute(adaptar_sql("""
            DELETE FROM legionella_registros
            WHERE centro IS NULL
               OR edificio IS NULL
               OR punto IS NULL
               OR tarea IS NULL
               OR TRIM(COALESCE(centro, '')) = ''
               OR TRIM(COALESCE(edificio, '')) = ''
               OR TRIM(COALESCE(punto, '')) = ''
               OR TRIM(COALESCE(tarea, '')) = ''
        """))

        registros_borrados = cur.rowcount

        cur.execute(adaptar_sql("""
            DELETE FROM legionella_incidencias
            WHERE centro IS NULL
               OR edificio IS NULL
               OR punto IS NULL
               OR tarea IS NULL
               OR TRIM(COALESCE(centro, '')) = ''
               OR TRIM(COALESCE(edificio, '')) = ''
               OR TRIM(COALESCE(punto, '')) = ''
               OR TRIM(COALESCE(tarea, '')) = ''
        """))

        incidencias_borradas = cur.rowcount

        conn.commit()
        return registros_borrados, incidencias_borradas

    except Exception:
        conn.rollback()
        raise

    finally:
        conn.close()


def sembrar_puntos_si_vacio():
    conn = conectar()
    cur = conn.cursor()
    creados = 0

    try:
        for centro, edificios in CENTROS.items():
            for edificio, puntos in edificios.items():
                for instalacion, nombre, tipo, ubicacion in puntos:
                    cur.execute(
                        adaptar_sql("""
                        SELECT COUNT(*)
                        FROM legionella_puntos
                        WHERE centro = ?
                          AND edificio = ?
                          AND instalacion = ?
                          AND nombre_punto = ?
                        """),
                        (centro, edificio, instalacion, nombre),
                    )

                    existe = cur.fetchone()[0]

                    if existe == 0:
                        cur.execute(
                            adaptar_sql("""
                            INSERT INTO legionella_puntos
                            (centro, edificio, instalacion, tipo_punto, nombre_punto, ubicacion, activo, observaciones)
                            VALUES (?, ?, ?, ?, ?, ?, 1, ?)
                            """),
                            (
                                centro,
                                edificio,
                                instalacion,
                                tipo,
                                nombre,
                                ubicacion,
                                "Alta inicial automática",
                            ),
                        )
                        creados += 1

        conn.commit()
        return creados

    except Exception:
        conn.rollback()
        raise

    finally:
        conn.close()


def evaluar_resultado(
    tipo_control,
    valor,
    valor_2=None,
    valor_3=None,
    consigna_minima=None,
    controla_consigna=1,
    valor_4=None
):
    try:
        valor = float(valor)
    except Exception:
        return "INCIDENCIA", "Valor no válido o vacío"

    if tipo_control == "Control sala ACS":
        try:
            acumulador = float(valor)
            impulsion = float(valor_2)
        except Exception:
            return "INCIDENCIA", "Temperaturas de sala ACS no válidas"

        if acumulador < 60:
            return "RIESGO", "Acumulador inferior a 60 ºC"

        if impulsion < 50:
            return "RIESGO", "Impulsión ACS inferior a 50 ºC"

        if valor_3 is not None:
            try:
                retorno = float(valor_3)
            except Exception:
                return "INCIDENCIA", "Temperatura de retorno ACS no válida"

            if retorno < 50:
                return "RIESGO", "Retorno ACS inferior a 50 ºC"

            return "OK", "Sala ACS correcta: acumulador, impulsión y retorno"

        return "OK", "Sala ACS correcta: acumulador e impulsión"

    if tipo_control == "Control válvula termostática":
        try:
            entrada = float(valor)
            salida = float(valor_2)
        except Exception:
            return "INCIDENCIA", "Temperaturas de válvula no válidas"

        # La salida mezclada es la temperatura de servicio de las duchas.
        # Se registra como dato de funcionamiento de la VTM, pero no se
        # fuerza aquí un rango general 38-50 ºC: las deficiencias del
        # checklist se evalúan al registrar el control.
        return "OK", "Válvula termostática correcta"

    if tipo_control == "Control circuito duchas mezclado":
        try:
            vmt_01 = float(valor)
            rt_01 = float(valor_2)
            vmt_02 = float(valor_3)
            rt_02 = float(valor_4)
        except Exception:
            return "INCIDENCIA", "Temperaturas del circuito mezclado no válidas"

        delta_chicas = vmt_01 - rt_01
        delta_chicos = vmt_02 - rt_02

        # VMT-01/VMT-02 y RT-01/RT-02 pertenecen al circuito ya mezclado.
        # Sus temperaturas y ΔT se conservan como datos técnicos de seguimiento,
        # sin aplicarles automáticamente el rango 38-50 ºC como criterio Legionella.

        return (
            "OK",
            f"Circuito mezclado correcto · ΔT chicas {delta_chicas:.1f} ºC · ΔT chicos {delta_chicos:.1f} ºC"
        )

    try:
        consigna_minima = float(consigna_minima)
    except Exception:
        consigna_minima = None

    controla_consigna = int(controla_consigna or 0)

    if tipo_control in [
        "Temperatura acumulador",
        "Temperatura retorno",
        "Temperatura impulsión ACS",
        "Temperatura punto terminal",
    ]:
        if controla_consigna == 0 or consigna_minima is None or consigna_minima <= 0:
            return "OK", "Registrado sin consigna automática"

        if valor >= consigna_minima:
            return "OK", "Correcto"

        return "RIESGO", f"{tipo_control} por debajo de {consigna_minima:g} ºC"

    if tipo_control == "Control AFS":
        if valor > 25:
            return "RIESGO", "Temperatura AFS elevada"

        if valor_2 is not None and not (0.2 <= float(valor_2) <= 1.0):
            return "RIESGO", "Cloro fuera de rango 0,2 - 1,0 mg/L"

        return "OK", "Control AFS correcto"

    if tipo_control == "Control ACS terminal mezclado":
        return (
            "OK",
            (
                f"Temperatura terminal mezclado registrada: {valor:.1f} ºC. "
                "No se aplica automáticamente la consigna general de 50 ºC "
                "porque el punto está aguas abajo de una válvula mezcladora."
            )
        )

    if tipo_control == "Control ACS terminal":
        if valor >= 50:
            return "OK", "Temperatura ACS terminal correcta"

        return "RIESGO", "Temperatura ACS terminal inferior a 50 ºC"

    if tipo_control == "Control punto terminal completo":
        if valor > 25:
            return "RIESGO", "Temperatura AFS elevada"

        if valor_2 is not None and not (0.2 <= float(valor_2) <= 1.0):
            return "RIESGO", "Cloro fuera de rango 0,2 - 1,0 mg/L"

        if valor_3 is not None and float(valor_3) < 50:
            return "RIESGO", "Temperatura ACS terminal inferior a 50 ºC"

        return "OK", "Control punto terminal completo correcto"

    if tipo_control == "Cloro residual":
        if 0.2 <= valor <= 1.0:
            return "OK", "Correcto"
        return "RIESGO", "Cloro fuera de rango 0,2 - 1,0 mg/L"

    if tipo_control == "Revisión trimestral acumulador ACS":
        try:
            revision_ok = int(float(valor)) == 1
        except Exception:
            revision_ok = False

        if revision_ok:
            return "OK", "Revisión trimestral del acumulador ACS correcta"

        return (
            "INCIDENCIA",
            "Revisión trimestral del acumulador ACS con deficiencias"
        )

    if tipo_control == "Revisión visual":
        if valor == 1:
            return "OK", "Correcto"
        return "INCIDENCIA", "Revisión visual desfavorable"

    if tipo_control == "Ruta semanal purgas P9":
        try:
            ruta_completa = int(float(valor)) == 1
        except Exception:
            ruta_completa = False

        if ruta_completa:
            return "OK", "Ruta semanal de purgas completada correctamente"

        return "INCIDENCIA", "Ruta semanal de purgas incompleta"

    if tipo_control == "Purga":
        if valor == 1:
            return "OK", "Correcto"
        return "INCIDENCIA", "Purga no realizada"

    if tipo_control == "Control depósitos solares":
        try:
            deposito_1 = float(valor)
            deposito_2 = float(valor_2)
            diferencia = abs(deposito_1 - deposito_2)
        except Exception:
            return "INCIDENCIA", "Temperaturas de depósitos solares no válidas"

        if diferencia > 10:
            return (
                "INCIDENCIA",
                f"Diferencia térmica elevada entre depósitos solares: {diferencia:.1f} ºC"
            )

        if diferencia > 5:
            return (
                "OK",
                f"Control registrado. Diferencia térmica a vigilar: {diferencia:.1f} ºC"
            )

        return "OK", f"Depósitos solares equilibrados: diferencia {diferencia:.1f} ºC"

    if tipo_control == "Choque térmico":
        try:
            temperatura_acumulador = float(valor)
            minutos_70 = float(valor_2)
            temperatura_terminal = float(valor_3)
        except Exception:
            return "INCIDENCIA", "Datos del choque térmico no válidos"

        if temperatura_acumulador < 70:
            return "RIESGO", "Choque térmico: acumulador no alcanzó 70 ºC"

        if minutos_70 < 120:
            return "RIESGO", "Choque térmico: no se mantuvieron 70 ºC durante 120 minutos"

        if temperatura_terminal < 60:
            return "RIESGO", "Choque térmico: no se alcanzaron 60 ºC en los puntos terminales"

        return "OK", "Desinfección térmica registrada correctamente"

    if tipo_control == "Puesta en servicio acumulador ACS":
        try:
            acumulador = float(valor)
            impulsion = float(valor_2)
            retorno = float(valor_3)
        except Exception:
            return "INCIDENCIA", "Temperaturas de puesta en servicio no válidas"

        if acumulador < 60:
            return "RIESGO", "Acumulador inferior a 60 ºC en puesta en servicio"

        if impulsion < 50:
            return "RIESGO", "Impulsión ACS inferior a 50 ºC en puesta en servicio"

        if retorno < 50:
            return "RIESGO", "Retorno ACS inferior a 50 ºC en puesta en servicio"

        return "OK", "Puesta en servicio ACS correcta"

    return "OK", "Registrado"

def operario_por_centro(centro):
    if centro == "Pearson 9":
        return "Luis Lozano"
    if centro == "Pearson 22":
        return "J.A. Almeda"
    return ""

def corregir_consignas_solares():
    ejecutar("""
        UPDATE legionella_tareas
        SET consigna_minima = 0,
            controla_consigna = 0
        WHERE instalacion = 'Solar'
           OR LOWER(COALESCE(punto, '')) LIKE ?
    """, ("%solar%",))
        
def existe_ot_legionella_abierta(centro, edificio, descripcion, planta=""):
    conn = conectar()
    cur = conn.cursor()

    try:
        planta = str(planta or "").strip()

        if planta:
            cur.execute(
                adaptar_sql("""
                SELECT COUNT(*)
                FROM ordenes_trabajo
                WHERE centro = ?
                  AND edificio = ?
                  AND COALESCE(planta, '') = ?
                  AND area = 'Legionella'
                  AND UPPER(COALESCE(origen, '')) = 'LEGIONELLA'
                  AND descripcion = ?
                  AND LOWER(COALESCE(estado, '')) NOT IN (
                        'finalizada',
                        'finalizado',
                        'cerrada',
                        'cerrado',
                        'cancelada',
                        'cancelado'
                  )
                """),
                (centro, edificio, planta, descripcion),
            )
        else:
            cur.execute(
                adaptar_sql("""
                SELECT COUNT(*)
                FROM ordenes_trabajo
                WHERE centro = ?
                  AND edificio = ?
                  AND area = 'Legionella'
                  AND UPPER(COALESCE(origen, '')) = 'LEGIONELLA'
                  AND descripcion = ?
                  AND LOWER(COALESCE(estado, '')) NOT IN (
                        'finalizada',
                        'finalizado',
                        'cerrada',
                        'cerrado',
                        'cancelada',
                        'cancelado'
                  )
                """),
                (centro, edificio, descripcion),
            )

        total = cur.fetchone()[0]
    finally:
        conn.close()

    return total > 0


def existe_incidencia_seguimiento_afs_p9_abierta():
    df = leer_df(
        """
        SELECT COUNT(*) AS total
        FROM legionella_incidencias
        WHERE centro = ?
          AND (
                UPPER(COALESCE(tarea, '')) = 'SEGUIMIENTO AFS P9'
                OR UPPER(COALESCE(descripcion, '')) LIKE '%SEGUIMIENTO AFS P9%'
          )
          AND LOWER(COALESCE(estado, '')) NOT IN (
                'cerrada',
                'cerrado',
                'finalizada',
                'finalizado',
                'cancelada',
                'cancelado'
          )
        """,
        ("Pearson 9",),
    )

    if df.empty:
        return False

    return int(df.iloc[0]["total"] or 0) > 0


def existe_ot_seguimiento_afs_p9_abierta():
    df = leer_df(
        """
        SELECT COUNT(*) AS total
        FROM ordenes_trabajo
        WHERE centro = ?
          AND area = 'Legionella'
          AND UPPER(COALESCE(origen, '')) = 'LEGIONELLA'
          AND UPPER(COALESCE(descripcion, '')) LIKE ?
          AND LOWER(COALESCE(estado, '')) NOT IN (
                'finalizada',
                'finalizado',
                'cerrada',
                'cerrado',
                'cancelada',
                'cancelado'
          )
        """,
        ("Pearson 9", "%SEGUIMIENTO AFS P9%"),
    )

    if df.empty:
        return False

    return int(df.iloc[0]["total"] or 0) > 0


def crear_ot_legionella(
    centro,
    edificio,
    punto,
    tarea,
    operario=None,
    punto_id=None,
    planta="",
    tarea_id=None,
):
    if not centro or not edificio or not punto or not tarea:
        return False

    # Protección atómica contra ejecuciones simultáneas del mismo control.
    bloqueo_conn = None
    bloqueo_cur = None
    clave_bloqueo = "|".join([
        str(centro or "").strip().lower(),
        str(edificio or "").strip().lower(),
        str(punto or "").strip().lower(),
        str(tarea or "").strip().lower(),
    ])

    if os.getenv("DATABASE_URL"):
        try:
            bloqueo_conn = conectar()
            bloqueo_cur = bloqueo_conn.cursor()
            bloqueo_cur.execute(
                "SELECT pg_advisory_lock(hashtext(%s))",
                (clave_bloqueo,),
            )
        except Exception:
            if bloqueo_conn is not None:
                try:
                    bloqueo_conn.close()
                except Exception:
                    pass
            bloqueo_conn = None
            bloqueo_cur = None

    try:
        return _crear_ot_legionella_bajo_bloqueo(
            centro=centro,
            edificio=edificio,
            punto=punto,
            tarea=tarea,
            operario=operario,
            punto_id=punto_id,
            planta=planta,
            tarea_id=tarea_id,
        )
    finally:
        if bloqueo_conn is not None:
            try:
                if bloqueo_cur is not None:
                    bloqueo_cur.execute(
                        "SELECT pg_advisory_unlock(hashtext(%s))",
                        (clave_bloqueo,),
                    )
            finally:
                bloqueo_conn.close()


def _crear_ot_legionella_bajo_bloqueo(
    centro,
    edificio,
    punto,
    tarea,
    operario=None,
    punto_id=None,
    planta="",
    tarea_id=None,
):
    from modules.ordenes import vincular_origen_ot

    # La ubicación real del punto es la fuente de verdad para la OT.
    # No dependemos de la planta copiada en la planificación, que puede
    # estar vacía o haber quedado desactualizada.
    planta_planificacion = str(planta or "").strip()
    planta = planta_planificacion

    try:
        if punto_id:
            df_punto_ot = leer_df(
                """
                SELECT planta
                FROM legionella_puntos
                WHERE id = ?
                LIMIT 1
                """,
                (int(punto_id),),
            )
        else:
            df_punto_ot = leer_df(
                """
                SELECT planta
                FROM legionella_puntos
                WHERE centro = ?
                  AND edificio = ?
                  AND TRIM(COALESCE(nombre_punto, '')) = ?
                  AND activo = 1
                ORDER BY id DESC
                LIMIT 1
                """,
                (centro, edificio, str(punto or "").strip()),
            )

        if not df_punto_ot.empty:
            planta_punto = str(
                df_punto_ot.iloc[0].get("planta")
                or ""
            ).strip()
            if planta_punto:
                planta = planta_punto
    except Exception:
        planta = planta_planificacion

    if str(tarea).startswith("CORRECTIVO LEGIONELLA"):
        descripcion = (
            f"{tarea} - {punto}\n\n"
            "⚠️ Correctivo Legionella: completar checklist interactivo antes de cerrar."
        )
    else:
        descripcion = f"Control Legionella - {tarea} - {punto}"

    if existe_ot_legionella_abierta(centro, edificio, descripcion, planta):
        return False

    numero_ot = obtener_siguiente_numero_ot(centro, "LEG")
    operario_final = operario or operario_por_centro(centro)

    datos_orden = (
        numero_ot,
        descripcion,
        "Abierta",
        centro,
        edificio,
        punto,
        "Legionella",
        "Alta",
        operario_final,
        "LEGIONELLA",
        "",
        "",
        "",
        "Operarios",
        "Interna",
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        0,
        0,
        "",
        planta,
    )

    numero_creado = crear_orden(datos_orden)

    # La planificación solo puede avanzar si la OT existe realmente
    # en la tabla de órdenes activas. Evita dar por creada una OT
    # si la inserción no ha dejado una fila persistida.
    if not numero_creado:
        return False

    df_ot_creada = leer_df(
        """
        SELECT numero_ot
        FROM ordenes_trabajo
        WHERE numero_ot = ?
        LIMIT 1
        """,
        (str(numero_creado),),
    )

    if df_ot_creada.empty:
        return False

    # Refuerzo de compatibilidad: crear_orden() ya persiste planta, pero
    # mantenemos esta escritura explícita para asegurar la ubicación real
    # del punto en instalaciones que todavía usen una versión anterior.
    if planta:
        ejecutar(
            """
            UPDATE ordenes_trabajo
            SET planta = ?
            WHERE numero_ot = ?
            """,
            (
                planta,
                str(numero_creado),
            ),
        )

    if punto_id:
        vincular_origen_ot(
            numero_ot=numero_creado,
            origen_tabla="legionella_puntos",
            origen_id=int(punto_id),
            id_punto_legionella=int(punto_id),
            id_tarea_legionella=(
                int(tarea_id)
                if tarea_id is not None
                else None
            ),
        )

    return True


def dias_frecuencia(tarea):
    """
    Frecuencias base utilizadas al sembrar nuevas tareas.

    Las tareas ya existentes conservan la frecuencia que tengas
    configurada en Planificación hasta que tú la cambies.
    """
    if tarea == "Control sala ACS":
        return 1

    if tarea in [
        "Purga",
        "Ruta semanal purgas P9",
    ]:
        return 7

    if tarea == "Revisión trimestral acumulador ACS":
        return 90

    if tarea == "Control válvula termostática":
        return 30

    if tarea in [
        "Revisión visual",
        "Temperatura punto terminal",
        "Control AFS",
        "Control ACS terminal",
        "Control punto terminal completo",
        "Control depósitos solares",
        "Control circuito duchas mezclado",
    ]:
        return 30

    return 30


def tareas_por_tipo_punto(tipo_punto, tipo_control_punto=""):
    
    if tipo_control_punto == "Sala ACS completa":
        return ["Control sala ACS"]

    if tipo_control_punto == "Válvula termostática":
        return ["Control válvula termostática"]
    
    if tipo_control_punto == "Choque térmico":
        return ["Choque térmico"]

    if tipo_control_punto == "Circuito mezclado duchas":
        return ["Control circuito duchas mezclado"]

    
    tareas = []

    if tipo_control_punto == "Acumulador":
        tareas.insert(0, "Temperatura acumulador")
        tareas.insert(1, "Temperatura impulsión ACS")

    elif tipo_control_punto == "Retorno":
        tareas.insert(0, "Temperatura retorno")

    elif tipo_control_punto in [
        "Solo AFS",
        "Seguimiento AFS (sin correctiva)",
    ]:
        tareas.insert(0, "Control AFS")

    elif tipo_control_punto == "Solo ACS":
        tareas.insert(0, "Control ACS terminal")

    elif tipo_control_punto == "ACS terminal mezclada":
        tareas.insert(0, "Control ACS terminal")

    elif tipo_control_punto == "ACS + AFS":
        tareas = ["Control punto terminal completo"]
        
    elif tipo_control_punto == "Solo temperatura":
        return ["Temperatura acumulador"]  

    elif tipo_control_punto == "Depósitos solares":
        return [
            "Control depósitos solares",
            "Purga",
        ]

    else:
        if tipo_punto == "acumulador":
            tareas.insert(0, "Temperatura acumulador")
            tareas.insert(1, "Temperatura impulsión ACS")
    
        elif tipo_punto == "acumulador_solar":
            tareas.insert(0, "Control depósitos solares")
            tareas.insert(1, "Purga")
    
        elif tipo_punto == "retorno":
            tareas.insert(0, "Temperatura retorno")

        elif tipo_punto in ["grifo", "ducha", "lavamanos", "fuente"]:
            tareas.insert(0, "Control AFS")
            tareas.insert(1, "Control ACS terminal")

        elif tipo_punto in ["Válvulas", "valvulas", "válvulas"]:
            return ["Control válvula termostática"]

    return tareas


def unidad_por_tarea(tarea):
    if tarea in [
        "Temperatura acumulador",
        "Temperatura retorno",
        "Temperatura impulsión ACS",
        "Temperatura punto terminal"
    ]:
        return "ºC"

    if tarea == "Cloro residual":
        return "mg/L"

    if tarea == "Control AFS":
        return "ºC / mg/L"

    if tarea == "Control ACS terminal":
        return "ºC"
        
    if tarea == "Control punto terminal completo":
        return "ºC / mg/L" 

    if tarea == "Revisión trimestral acumulador ACS":
        return "OK/KO"

    if tarea == "Revisión visual":
        return "OK/KO"

    if tarea in [
        "Purga",
        "Ruta semanal purgas P9",
    ]:
        return "Sí/No"
        
    if tarea == "Control sala ACS":
        return "ºC"
        
    if tarea == "Control válvula termostática":
        return "ºC"

    if tarea == "Control circuito duchas mezclado":
        return "ºC"

    if tarea == "Control depósitos solares":
        return "ºC"

    if tarea == "Limpieza y desinfección acumulador":
        return "Sí/No"

    if tarea == "Limpieza y desinfección depósito AFCH":
        return "Sí/No"

    if tarea == "Puesta en servicio acumulador ACS":
        return "ºC"

    if tarea == "Choque térmico":
        return "ºC / min"

    return ""


def existe_plan_legionella(punto_id, tarea):
    df = leer_df("""
        SELECT COUNT(*) AS total
        FROM legionella_tareas
        WHERE punto_id = ?
          AND tarea = ?
          AND activo = 1
    """, (punto_id, tarea))

    return int(df.loc[0, "total"]) > 0


def sembrar_planificacion_legionella(fecha_inicio):
    puntos_df = leer_df("""
        SELECT *
        FROM legionella_puntos
        WHERE activo = 1
          AND centro IS NOT NULL
          AND edificio IS NOT NULL
          AND nombre_punto IS NOT NULL
        ORDER BY centro, edificio, instalacion, nombre_punto
    """)

    if puntos_df.empty:
        return 0

    creadas = 0

    for _, punto in puntos_df.iterrows():
        punto_id = int(punto["id"])
        centro = punto["centro"]
        edificio = punto["edificio"]
        planta = str(punto.get("planta") or "").strip()
        instalacion = punto["instalacion"]
        nombre_punto = punto["nombre_punto"]
        tipo_punto = punto["tipo_punto"]
        tipo_control_punto = punto.get("tipo_control_punto", "")
        operario = operario_por_centro(centro)

        for tarea in tareas_por_tipo_punto(
            tipo_punto,
            tipo_control_punto
        ):
            if existe_plan_legionella(punto_id, tarea):
                continue

            frecuencia = dias_frecuencia(tarea)
            unidad = unidad_por_tarea(tarea)
            consigna_minima = 60
            controla_consigna = 1
            
            if instalacion == "Solar":
                consigna_minima = 0
                controla_consigna = 0
            
            if tarea == "Temperatura retorno":
                consigna_minima = 50
                controla_consigna = 1
            
            if tarea == "Temperatura impulsión ACS":
                consigna_minima = 50
                controla_consigna = 1
            
            if tarea in [
                "Cloro residual",
                "Control AFS",
                "Control ACS terminal",
                "Control sala ACS",
                "Control válvula termostática",
                "Control circuito duchas mezclado",
            ]:
                consigna_minima = 0
                controla_consigna = 0

            ejecutar("""
                INSERT INTO legionella_tareas
                (punto_id, centro, edificio, planta, instalacion, punto, tarea, tipo_control,
                 frecuencia, frecuencia_dias, unidad, fecha_inicio, ultima_fecha,
                 proxima_fecha, operario, activo, generar_ot,
                 consigna_minima, controla_consigna, observaciones)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, 1, 1, ?, ?, ?)
            """, (
                punto_id,
                centro,
                edificio,
                planta,
                instalacion,
                nombre_punto,
                tarea,
                tarea,
                f"{frecuencia} días",
                frecuencia,
                unidad,
                fecha_inicio,      # fecha_inicio
                fecha_inicio,      # proxima_fecha
                operario,          # operario
                consigna_minima,   # consigna
                controla_consigna, # controla
                "Planificación inicial automática"
            ))

            creadas += 1

    return creadas



def asegurar_ruta_semanal_purgas_p9():
    """
    Crea una única planificación semanal para los puntos de poco uso
    de Pearson 9 actualmente identificados:

    - AFS-04 · Grifo comedor alumnos (bajo uso)
    - AFS-08 · Grifo taller (poco uso)

    No modifica ni sustituye los controles AFS mensuales existentes.
    """
    nombre_tarea = "Ruta semanal purgas P9"
    nombre_ruta = "Ruta semanal purgas · AFS-04 + AFS-08"

    # Si ya existe una ruta activa, no se duplica.
    df_existente = leer_df("""
        SELECT id
        FROM legionella_tareas
        WHERE centro = ?
          AND tarea = ?
          AND activo = 1
        ORDER BY id DESC
        LIMIT 1
    """, (
        "Pearson 9",
        nombre_tarea,
    ))

    if not df_existente.empty:
        return int(df_existente.iloc[0]["id"])

    # Localizamos los dos puntos reales existentes.
    df_afs04 = leer_df("""
        SELECT *
        FROM legionella_puntos
        WHERE centro = ?
          AND activo = 1
          AND LOWER(COALESCE(nombre_punto, '')) LIKE ?
        ORDER BY id DESC
        LIMIT 1
    """, (
        "Pearson 9",
        "%afs-04%",
    ))

    df_afs08 = leer_df("""
        SELECT *
        FROM legionella_puntos
        WHERE centro = ?
          AND activo = 1
          AND LOWER(COALESCE(nombre_punto, '')) LIKE ?
        ORDER BY id DESC
        LIMIT 1
    """, (
        "Pearson 9",
        "%afs-08%",
    ))

    # No inventamos puntos. Si alguno falta, no creamos la ruta.
    if df_afs04.empty or df_afs08.empty:
        return None

    punto_base = df_afs04.iloc[0].to_dict()

    punto_id = int(punto_base["id"])
    centro = str(
        punto_base.get("centro")
        or "Pearson 9"
    ).strip()

    edificio = str(
        punto_base.get("edificio")
        or "Edif. A"
    ).strip()

    planta = str(
        punto_base.get("planta")
        or ""
    ).strip()

    instalacion = str(
        punto_base.get("instalacion")
        or "AFCH"
    ).strip()

    fecha_inicio = "2026-09-01"
    frecuencia = 7
    operario = "Luis Lozano"

    ejecutar("""
        INSERT INTO legionella_tareas
        (
            punto_id,
            centro,
            edificio,
            planta,
            instalacion,
            punto,
            tarea,
            tipo_control,
            frecuencia,
            frecuencia_dias,
            unidad,
            fecha_inicio,
            ultima_fecha,
            proxima_fecha,
            operario,
            activo,
            generar_ot,
            consigna_minima,
            controla_consigna,
            observaciones,
            tipo_planificacion
        )
        VALUES (
            ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
            ?, NULL, ?, ?, 1, 1, 0, 0, ?, ?
        )
    """, (
        punto_id,
        centro,
        edificio,
        planta,
        instalacion,
        nombre_ruta,
        nombre_tarea,
        nombre_tarea,
        "7 días",
        frecuencia,
        "Sí/No",
        fecha_inicio,
        fecha_inicio,
        operario,
        (
            "Ruta semanal Pearson 9. "
            "Incluye AFS-04 Grifo comedor alumnos (bajo uso) "
            "y AFS-08 Grifo taller (poco uso)."
        ),
        "Automática",
    ))

    df_nueva = leer_df("""
        SELECT id
        FROM legionella_tareas
        WHERE centro = ?
          AND tarea = ?
          AND activo = 1
        ORDER BY id DESC
        LIMIT 1
    """, (
        "Pearson 9",
        nombre_tarea,
    ))

    if df_nueva.empty:
        return None

    return int(df_nueva.iloc[0]["id"])



def obtener_puntos_ruta_semanal_p9():
    """
    Devuelve los dos puntos reales que forman la ruta semanal P9.
    La ruta solo registra PURGA; no sustituye ni modifica sus controles AFS mensuales.
    """
    puntos = []

    for codigo in ("AFS-04", "AFS-08"):
        df = leer_df("""
            SELECT *
            FROM legionella_puntos
            WHERE centro = ?
              AND activo = 1
              AND LOWER(COALESCE(nombre_punto, '')) LIKE ?
            ORDER BY id DESC
            LIMIT 1
        """, (
            "Pearson 9",
            f"%{codigo.lower()}%",
        ))

        if not df.empty:
            puntos.append(df.iloc[0].to_dict())

    return puntos


def registrar_ruta_semanal_purgas_p9(
    fecha_registro,
    operario,
    purga_afs04,
    purga_afs08,
    observaciones=""
):
    """
    Registra dos controles individuales de tipo Purga:
    - AFS-04
    - AFS-08

    No registra temperatura, cloro, aireador ni revisión visual.
    Tampoco altera la planificación mensual Control AFS de esos puntos.
    """
    if not purga_afs04 or not purga_afs08:
        return "ERROR", "Debes confirmar la purga de AFS-04 y AFS-08."

    puntos = obtener_puntos_ruta_semanal_p9()

    if len(puntos) != 2:
        return (
            "ERROR",
            "No se han localizado correctamente AFS-04 y AFS-08 en Pearson 9."
        )

    por_codigo = {}
    for punto in puntos:
        nombre = str(punto.get("nombre_punto") or "").upper()
        if "AFS-04" in nombre:
            por_codigo["AFS-04"] = punto
        if "AFS-08" in nombre:
            por_codigo["AFS-08"] = punto

    if "AFS-04" not in por_codigo or "AFS-08" not in por_codigo:
        return (
            "ERROR",
            "La ruta semanal necesita los puntos AFS-04 y AFS-08 activos."
        )

    resultados = []

    for codigo in ("AFS-04", "AFS-08"):
        punto = por_codigo[codigo]

        estado, resultado = registrar_control(
            fecha_registro,
            punto,
            "Purga",
            "Purga",
            1,
            None,
            None,
            "Sí/No",
            operario,
            (
                f"Ruta semanal purgas P9 · {codigo}"
                + (f"\n{observaciones}" if observaciones else "")
            ),
            "",
        )

        if estado != "OK":
            return estado, resultado

        resultados.append(f"{codigo}: {resultado}")

    # La ruta es una planificación agrupada. Sus registros individuales
    # son 'Purga', por lo que avanzamos aquí únicamente la fecha de la ruta.
    df_ruta = leer_df("""
        SELECT id, frecuencia_dias, proxima_fecha
        FROM legionella_tareas
        WHERE centro = ?
          AND tarea = ?
          AND activo = 1
        ORDER BY id DESC
        LIMIT 1
    """, (
        "Pearson 9",
        "Ruta semanal purgas P9",
    ))

    if not df_ruta.empty:
        id_ruta = int(df_ruta.iloc[0]["id"])
        frecuencia = int(df_ruta.iloc[0]["frecuencia_dias"] or 7)
        proxima_actual = str(
            df_ruta.iloc[0].get("proxima_fecha") or fecha_registro
        ).strip()

        proxima = ajustar_proxima_fecha_legionella(
            proxima_actual or fecha_registro,
            frecuencia
        )

        fecha_dt = pd.to_datetime(fecha_registro, errors="coerce")

        while pd.notna(fecha_dt) and proxima <= fecha_dt:
            proxima = ajustar_proxima_fecha_legionella(
                proxima,
                frecuencia
            )

        ejecutar("""
            UPDATE legionella_tareas
            SET ultima_fecha = ?,
                proxima_fecha = ?
            WHERE id = ?
        """, (
            fecha_registro,
            proxima.strftime("%Y-%m-%d"),
            id_ruta,
        ))

    return "OK", "Ruta semanal P9 registrada: purgas AFS-04 y AFS-08 realizadas."

def obtener_planificacion_legionella():
    return leer_df("""
        SELECT id, centro, edificio, planta, instalacion, punto, tarea, tipo_control,
               frecuencia_dias, proxima_fecha, operario, activo,
               generar_ot, consigna_minima, controla_consigna,
               tipo_planificacion
        FROM legionella_tareas
        WHERE centro IS NOT NULL
          AND edificio IS NOT NULL
          AND punto IS NOT NULL
          AND tarea IS NOT NULL
        ORDER BY centro, edificio, punto, tarea
    """)


def actualizar_plan_legionella(
    tarea_id,
    frecuencia_dias,
    proxima_fecha,
    operario,
    generar_ot,
    activo,
    consigna_minima,
    controla_consigna
):
    ejecutar("""
        UPDATE legionella_tareas
        SET frecuencia_dias = ?,
            frecuencia = ?,
            proxima_fecha = ?,
            operario = ?,
            generar_ot = ?,
            activo = ?,
            consigna_minima = ?,
            controla_consigna = ?
        WHERE id = ?
    """, (
        int(frecuencia_dias),
        f"{int(frecuencia_dias)} días",
        proxima_fecha,
        operario,
        1 if generar_ot else 0,
        1 if activo else 0,
        float(consigna_minima or 0),
        1 if controla_consigna else 0,
        int(tarea_id)
    ))

def borrar_plan_legionella(tarea_id):
    ejecutar("""
        DELETE FROM legionella_tareas
        WHERE id = ?
    """, (int(tarea_id),))

def crear_punto_legionella(
    centro,
    edificio,
    instalacion,
    tipo_punto,
    tipo_control_punto,
    nombre_punto,
    ubicacion,
    numero_terminales,
    observaciones,
    planta="",
):
    ejecutar("""
        INSERT INTO legionella_puntos
        (
            centro,
            edificio,
            planta,
            instalacion,
            tipo_punto,
            tipo_control_punto,
            nombre_punto,
            ubicacion,
            numero_terminales,
            activo,
            observaciones
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
    """, (
        centro,
        edificio,
        planta,
        instalacion,
        tipo_punto,
        tipo_control_punto,
        nombre_punto,
        ubicacion,
        numero_terminales,
        observaciones
    ))


def actualizar_estado_punto_legionella(punto_id, activo):
    ejecutar("""
        UPDATE legionella_puntos
        SET activo = ?
        WHERE id = ?
    """, (
        1 if activo else 0,
        int(punto_id)
    ))


def obtener_puntos_legionella_admin():
    return leer_df("""
        SELECT id,
               centro,
               edificio,
               planta,
               instalacion,
               tipo_punto,
               tipo_control_punto,
               nombre_punto,
               ubicacion,
               numero_terminales,
               ubicacion_exacta,
               plano_nombre,
               plano_data,
               activo,
               observaciones,
               categoria_panel,
               subcategoria_panel,
               codigo_panel
        FROM legionella_puntos
        ORDER BY centro, edificio, instalacion, nombre_punto
    """)

def borrar_punto_legionella(id_punto):
    conn = conectar()
    cursor = conn.cursor()

    try:
        cursor.execute(
            adaptar_sql("""
                SELECT centro, edificio, nombre_punto
                FROM legionella_puntos
                WHERE id = ?
            """),
            (int(id_punto),)
        )

        fila = cursor.fetchone()

        if not fila:
            st.error("No se ha encontrado el punto Legionella.")
            return False

        centro, edificio, nombre_punto = fila

        # Borra planificación asociada
        try:
            cursor.execute(
                adaptar_sql("DELETE FROM legionella_tareas WHERE punto_id = ?"),
                (int(id_punto),)
            )
        except Exception:
            pass

        # Borra también tareas antiguas asociadas por texto
        try:
            cursor.execute(
                adaptar_sql("""
                    DELETE FROM legionella_tareas
                    WHERE centro = ?
                      AND edificio = ?
                      AND punto = ?
                """),
                (centro, edificio, nombre_punto)
            )
        except Exception:
            pass

        # Borra registros asociados
        try:
            cursor.execute(
                adaptar_sql("DELETE FROM legionella_registros WHERE punto_id = ?"),
                (int(id_punto),)
            )
        except Exception:
            pass

        # Borra registros antiguos asociados por texto
        try:
            cursor.execute(
                adaptar_sql("""
                    DELETE FROM legionella_registros
                    WHERE centro = ?
                      AND edificio = ?
                      AND punto = ?
                """),
                (centro, edificio, nombre_punto)
            )
        except Exception:
            pass

        # Borra incidencias asociadas
        try:
            cursor.execute(
                adaptar_sql("""
                    DELETE FROM legionella_incidencias
                    WHERE centro = ?
                      AND edificio = ?
                      AND punto = ?
                """),
                (centro, edificio, nombre_punto)
            )
        except Exception:
            pass

        # Borra el punto
        cursor.execute(
            adaptar_sql("DELETE FROM legionella_puntos WHERE id = ?"),
            (int(id_punto),)
        )

        conn.commit()
        st.cache_data.clear()
        return True

    except Exception as e:
        conn.rollback()
        st.error(f"Error al borrar el punto Legionella: {e}")
        return False

    finally:
        conn.close()


def calcular_estado_control(proxima_fecha):
    hoy = pd.Timestamp(date.today())

    if proxima_fecha <= hoy:
        return "🔴 TOCA"

    if proxima_fecha <= hoy + pd.Timedelta(days=30):
        return "🟠 PRÓXIMO"

    return "🟢 OK"



def ajustar_proxima_fecha_legionella(fecha_base, frecuencia_dias):
    """
    Mantiene la frecuencia configurada.

    Solo para controles diarios (1 día):
    si la siguiente fecha cae en sábado o domingo,
    la mueve al lunes siguiente para no generar OT de fin de semana.

    Las frecuencias de 7, 30, 90 días, etc. no se modifican.
    """
    fecha = pd.to_datetime(fecha_base)
    frecuencia = int(frecuencia_dias or 1)

    proxima = fecha + pd.Timedelta(days=frecuencia)

    if frecuencia == 1:
        if proxima.weekday() == 5:       # sábado
            proxima += pd.Timedelta(days=2)
        elif proxima.weekday() == 6:     # domingo
            proxima += pd.Timedelta(days=1)

    return proxima


def generar_ots_legionella_planificadas():
    hoy_txt = date.today().strftime("%Y-%m-%d")

    df = leer_df("""
        SELECT id, punto_id, centro, edificio, planta, punto, tarea,
               frecuencia_dias, proxima_fecha, operario
        FROM legionella_tareas
        WHERE activo = 1
          AND generar_ot = 1
          AND proxima_fecha IS NOT NULL
          AND TRIM(COALESCE(proxima_fecha, '')) <> ''
          AND SUBSTR(proxima_fecha, 1, 10) <= ?
    """, (hoy_txt,))

    if df.empty:
        return 0, "No hay controles planificados que toquen hoy."

    creadas = 0
    ya_existia = 0

    for _, fila in df.iterrows():
        creada = crear_ot_legionella(
            fila["centro"],
            fila["edificio"],
            fila["punto"],
            fila["tarea"],
            fila["operario"],
            punto_id=fila.get("punto_id"),
            planta=fila.get("planta", ""),
            tarea_id=fila.get("id"),
        )

        if creada:
            # Igual que en Preventivo: crear la OT NO mueve el vencimiento.
            # La próxima fecha se recalcula únicamente cuando el control
            # queda realmente registrado, desde la fecha real de ejecución.
            creadas += 1
        else:
            ya_existia += 1

    if creadas > 0:
        return creadas, f"Se han creado {creadas} OT de Legionella planificadas."

    if ya_existia > 0:
        return 0, "Ya existen OT abiertas para esos controles."

    return 0, "No se ha creado ninguna OT."


def generar_ots_legionella_si_toca():
    df_plan = leer_df("""
        SELECT COUNT(*) AS total
        FROM legionella_tareas
        WHERE centro IS NOT NULL
          AND edificio IS NOT NULL
          AND punto IS NOT NULL
          AND tarea IS NOT NULL
          AND activo = 1
    """)

    try:
        total_plan = int(df_plan.loc[0, "total"])
    except Exception:
        total_plan = 0

    if total_plan > 0:
        return generar_ots_legionella_planificadas()

    df = leer_df("""
        SELECT fecha, centro, edificio, punto, tarea, resultado
        FROM legionella_registros
        WHERE centro IS NOT NULL
          AND edificio IS NOT NULL
          AND punto IS NOT NULL
          AND tarea IS NOT NULL
        ORDER BY fecha DESC, id DESC
    """)

    if df.empty:
        return 0, "Sin registros todavía"

    df["fecha"] = pd.to_datetime(df["fecha"])

    df_ultimos = (
        df.sort_values("fecha", ascending=False)
        .drop_duplicates(subset=["centro", "edificio", "planta", "punto", "tarea"])
        .copy()
    )

    df_ultimos["frecuencia_dias"] = df_ultimos["tarea"].apply(dias_frecuencia)
    df_ultimos["proxima_fecha"] = (
        df_ultimos["fecha"] + pd.to_timedelta(df_ultimos["frecuencia_dias"], unit="D")
    )
    df_ultimos["estado_control"] = df_ultimos["proxima_fecha"].apply(calcular_estado_control)

    creadas = 0
    ya_existia = 0
    no_toca = 0

    for _, fila in df_ultimos.iterrows():
        if fila["estado_control"] == "🔴 TOCA":
            creada = crear_ot_legionella(
                fila["centro"],
                fila["edificio"],
                fila["punto"],
                fila["tarea"],
            )
            if creada:
                creadas += 1
            else:
                ya_existia += 1
        else:
            no_toca += 1

    if creadas > 0:
        mensaje = f"Se han creado {creadas} órdenes automáticamente"
    elif ya_existia > 0:
        mensaje = "Ya existen órdenes abiertas de Legionella"
    else:
        mensaje = "No toca todavía (controles en fecha o próximos)"

    return creadas, mensaje


def registrar_control(
    fecha_registro,
    punto,
    tarea,
    tipo_control,
    valor,
    valor_2,
    valor_3,
    unidad,
    operario,
    observaciones,
    ruta_foto="",
    valor_4=None,
    tarea_id=None
):
    centro = punto.get("centro")
    edificio = punto.get("edificio")
    planta = str(punto.get("planta") or "").strip()
    instalacion = punto.get("instalacion") or ""
    punto_id = punto.get("id")
    punto_nombre = punto.get("nombre_punto")

    if not centro or not edificio or not punto_nombre:
        return "ERROR", "Punto incompleto. No se ha guardado el registro."

    if not tarea or not tipo_control:
        return "ERROR", "Tarea o tipo de control vacío. No se ha guardado el registro."

    if valor is None:
        return "ERROR", "Valor no válido. No se ha guardado el registro."

    # PURGA:
    # valor = 1 confirma que la purga se ha realizado.
    # valor_2 conserva la medición asociada (temperatura o cloro).
    # Si valor != 1, no se guarda ni se avanza la planificación.
    if str(tipo_control or "").strip() == "Purga":
        try:
            purga_realizada = int(float(valor)) == 1
        except Exception:
            purga_realizada = False

        if not purga_realizada:
            return (
                "ERROR",
                "La purga sigue pendiente. "
                "Realízala antes de guardar y finalizar esta OT."
            )

    # Buscar consigna configurada para esta tarea/punto.
    # Si la OT conserva la vinculación exacta, usamos ese id de planificación.
    consigna_minima = 0
    controla_consigna = 0

    try:
        if tarea_id:
            df_consigna = leer_df("""
                SELECT consigna_minima, controla_consigna
                FROM legionella_tareas
                WHERE id = ?
                  AND activo = 1
                LIMIT 1
            """, (int(tarea_id),))
        else:
            df_consigna = leer_df("""
                SELECT consigna_minima, controla_consigna
                FROM legionella_tareas
                WHERE centro = ?
                  AND edificio = ?
                  AND punto = ?
                  AND tarea = ?
                  AND activo = 1
                ORDER BY id DESC
                LIMIT 1
            """, (centro, edificio, punto_nombre, tarea))

        if not df_consigna.empty:
            consigna_minima = float(df_consigna.iloc[0]["consigna_minima"] or 0)
            controla_consigna = int(df_consigna.iloc[0]["controla_consigna"] or 0)

    except Exception:
        consigna_minima = 0
        controla_consigna = 0

    estado, resultado = evaluar_resultado(
        tipo_control,
        valor,
        valor_2,
        valor_3,
        consigna_minima,
        controla_consigna,
        valor_4
    )

    # En las válvulas termostáticas, las temperaturas quedan registradas
    # como datos de funcionamiento. Las anomalías que generan correctiva
    # proceden del checklist técnico realizado por el operario.
    if str(tipo_control or "").strip() == "Control válvula termostática":
        texto_checklist = str(observaciones or "")
        deficiencias_vtm = []

        if "Sin fugas: No" in texto_checklist:
            deficiencias_vtm.append("Fuga detectada en válvula termostática")
        if "Cabezal correcto: No" in texto_checklist:
            deficiencias_vtm.append("Cabezal termostático a revisar")
        if "Regulación estable: No" in texto_checklist:
            deficiencias_vtm.append("Regulación de válvula termostática inestable")
        if "Acceso revisado: No" in texto_checklist:
            deficiencias_vtm.append("Acceso a válvula termostática deficiente o pendiente de adecuar")

        if deficiencias_vtm:
            estado = "INCIDENCIA"
            resultado = " · ".join(deficiencias_vtm)
        else:
            estado = "OK"
            resultado = "Válvula termostática correcta"

    es_seguimiento_afs_p9 = (
        str(centro or "").strip() == "Pearson 9"
        and str(punto_nombre or "").strip() == "Entrada general AFS"
        and str(tipo_control or "").strip() == "Control AFS"
    )

    if es_seguimiento_afs_p9:
        resultado = (
            f"Seguimiento AFS sin correctiva automática · {resultado}"
        )
        estado = "SEGUIMIENTO"

    ejecutar(
        """
        INSERT INTO legionella_registros
        (fecha, centro, edificio, planta, instalacion, punto_id, tarea_id, punto, tarea, tipo_control,
         valor, valor_2, valor_3, valor_4, unidad, estado, resultado, operario, observaciones, foto)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            fecha_registro,
            centro,
            edificio,
            planta,
            instalacion,
            punto_id,
            int(tarea_id) if tarea_id else None,
            punto_nombre,
            tarea,
            tipo_control,
            valor,
            valor_2,
            valor_3,
            valor_4,
            unidad,
            estado,
            resultado,
            operario,
            observaciones,
            ruta_foto,
        ),
    )

    try:
        if tarea_id:
            df_plan = leer_df("""
                SELECT id, frecuencia_dias, generar_ot, proxima_fecha
                FROM legionella_tareas
                WHERE id = ?
                  AND activo = 1
                LIMIT 1
            """, (int(tarea_id),))
        else:
            # Compatibilidad con controles antiguos o manuales sin vínculo de OT.
            df_plan = leer_df("""
                SELECT id, frecuencia_dias, generar_ot, proxima_fecha
                FROM legionella_tareas
                WHERE centro = ?
                  AND edificio = ?
                  AND punto = ?
                  AND tarea = ?
                  AND activo = 1
                ORDER BY id DESC
                LIMIT 1
            """, (centro, edificio, punto_nombre, tarea))

        if not df_plan.empty:
            id_plan = int(df_plan.iloc[0]["id"])

            if tarea == "Puesta en servicio acumulador ACS":
                ejecutar("""
                    UPDATE legionella_tareas
                    SET ultima_fecha = ?,
                        proxima_fecha = NULL,
                        activo = 0,
                        generar_ot = 0
                    WHERE id = ?
                """, (
                    fecha_registro,
                    id_plan
                ))
            else:
                frecuencia = int(
                    df_plan.iloc[0]["frecuencia_dias"]
                    or dias_frecuencia(tarea)
                )

                # La próxima fecha se calcula siempre desde la fecha real
                # en la que se ha ejecutado el control.
                # Así, si una OT planificada se realiza antes o después
                # de la fecha prevista, la siguiente frecuencia parte
                # de la ejecución real y no del calendario anterior.
                proxima = ajustar_proxima_fecha_legionella(
                    fecha_registro,
                    frecuencia
                )

                proxima_txt = proxima.strftime(
                    "%Y-%m-%d"
                )

                ejecutar("""
                    UPDATE legionella_tareas
                    SET ultima_fecha = ?,
                        proxima_fecha = ?
                    WHERE id = ?
                """, (
                    fecha_registro,
                    proxima_txt,
                    id_plan
                ))
    except Exception as e:
        print(
            f"[LEGIONELLA] No se pudo actualizar planificación "
            f"tras registrar control: {type(e).__name__}: {e}"
        )

    # Este punto es únicamente de seguimiento temporal. Registra valores
    # reales de temperatura/cloro, pero nunca abre incidencia ni correctivo.
    if es_seguimiento_afs_p9:
        return "SEGUIMIENTO", resultado

    if estado in ["RIESGO", "INCIDENCIA"]:
        if centro and edificio and punto_nombre and tarea:
            ejecutar(
                """
                INSERT INTO legionella_incidencias
                (fecha_apertura, centro, edificio, planta, punto, tarea, descripcion, estado, prioridad, operario)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'Abierta', 'Alta', ?)
                """,
                (
                    datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    centro,
                    edificio,
                    planta,
                    punto_nombre,
                    tarea,
                    resultado + (" | " + observaciones if observaciones else ""),
                    operario,
                ),
            )

            crear_ot_legionella(
                centro,
                edificio,
                punto_nombre,
                f"CORRECTIVO LEGIONELLA - {tarea} - {resultado}",
                operario,
                punto_id=punto_id,
                planta=planta,
            )

    return estado, resultado
    
def crear_tarea_legionella_manual(
    punto_id,
    centro,
    edificio,
    instalacion,
    punto,
    tarea,
    frecuencia_dias,
    unidad,
    operario,
    generar_ot,
    fecha_programada=None,
    planta="",
):
    consigna_minima = 0
    controla_consigna = 0

    if tarea == "Temperatura acumulador":
        consigna_minima = 60
        controla_consigna = 1

    elif tarea in [
        "Temperatura retorno",
        "Temperatura impulsión ACS",
        "Temperatura punto terminal"
    ]:
        consigna_minima = 50
        controla_consigna = 1

    es_puesta_servicio = (
        tarea == "Puesta en servicio acumulador ACS"
    )

    if fecha_programada:
        fecha_inicio = str(fecha_programada)
    else:
        fecha_inicio = date.today().strftime("%Y-%m-%d")

    frecuencia_real = 1 if es_puesta_servicio else int(frecuencia_dias)

    observaciones_tarea = (
        "Actuación extraordinaria de una sola ejecución"
        if es_puesta_servicio
        else "Tarea especial creada manualmente"
    )

    ejecutar("""
        INSERT INTO legionella_tareas
        (
            punto_id,
            centro,
            edificio,
            planta,
            instalacion,
            punto,
            tarea,
            tipo_control,
            frecuencia,
            frecuencia_dias,
            unidad,
            fecha_inicio,
            ultima_fecha,
            proxima_fecha,
            operario,
            activo,
            generar_ot,
            tipo_planificacion,
            consigna_minima,
            controla_consigna,
            observaciones
        )
        VALUES
        (
            ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL,
            ?, ?, 1, ?, ?, ?, ?, ?
        )
    """, (
        int(punto_id),
        centro,
        edificio,
        planta,
        instalacion,
        punto,
        tarea,
        tarea,
        "Única ejecución" if es_puesta_servicio else f"{frecuencia_real} días",
        frecuencia_real,
        unidad,
        fecha_inicio,
        fecha_inicio,
        operario,
        1 if generar_ot else 0,
        "Especial única" if es_puesta_servicio else "Especial",
        consigna_minima,
        controla_consigna,
        observaciones_tarea,
    ))

def asegurar_columnas_plano_legionella():

    try:
        ejecutar("""
            ALTER TABLE legionella_puntos
            ADD COLUMN ubicacion_exacta TEXT
        """)
    except Exception:
        pass

    try:
        ejecutar("""
            ALTER TABLE legionella_puntos
            ADD COLUMN plano_nombre TEXT
        """)
    except Exception:
        pass

    try:
        if os.getenv("DATABASE_URL"):
            ejecutar("""
                ALTER TABLE legionella_puntos
                ADD COLUMN plano_data BYTEA
            """)
        else:
            ejecutar("""
                ALTER TABLE legionella_puntos
                ADD COLUMN plano_data BLOB
            """)
    except Exception:
        pass

    try:
        ejecutar("""
            ALTER TABLE legionella_puntos
            ADD COLUMN tipo_control_punto TEXT
        """)
    except Exception:
        pass

    try:
        ejecutar("""
            ALTER TABLE legionella_puntos
            ADD COLUMN numero_terminales INTEGER DEFAULT 1
        """)
    except Exception:
        pass

def actualizar_punto_legionella(
    punto_id,
    centro,
    edificio,
    instalacion,
    tipo_punto,
    tipo_control_punto,
    nombre_punto,
    ubicacion,
    numero_terminales,
    ubicacion_exacta,
    observaciones,
    activo,
    plano_nombre=None,
    plano_data=None,
    categoria_panel=None,
    subcategoria_panel=None,
    codigo_panel=None,
    planta=None,
):
    ejecutar("""
        UPDATE legionella_puntos
        SET centro = ?,
            edificio = ?,
            planta = COALESCE(?, planta),
            instalacion = ?,
            tipo_punto = ?,
            tipo_control_punto = ?,
            nombre_punto = ?,
            ubicacion = ?,
            numero_terminales = ?,
            ubicacion_exacta = ?,
            observaciones = ?,
            activo = ?,
            plano_nombre = COALESCE(?, plano_nombre),
            plano_data = COALESCE(?, plano_data),
            categoria_panel = ?,
            subcategoria_panel = ?,
            codigo_panel = ?
        WHERE id = ?
    """, (
        centro,
        edificio,
        planta,
        instalacion,
        tipo_punto,
        tipo_control_punto,
        nombre_punto,
        ubicacion,
        numero_terminales,
        ubicacion_exacta,
        observaciones,
        1 if activo else 0,
        plano_nombre,
        plano_data,
        categoria_panel,
        subcategoria_panel,
        codigo_panel,
        int(punto_id)
    ))

    ejecutar("""
        UPDATE legionella_tareas
        SET centro = ?,
            edificio = ?,
            planta = ?,
            instalacion = ?,
            punto = ?
        WHERE punto_id = ?
    """, (
        centro,
        edificio,
        str(planta or "").strip(),
        instalacion,
        nombre_punto,
        int(punto_id),
    ))


def limpiar_puntos_duplicados_legionella():
    df = leer_df("""
        SELECT id, centro, edificio, instalacion, tipo_punto, nombre_punto, ubicacion
        FROM legionella_puntos
        ORDER BY id
    """)

    if df.empty:
        return 0

    df["clave"] = (
        df["centro"].astype(str).str.strip().str.lower() + "|" +
        df["edificio"].astype(str).str.strip().str.lower() + "|" +
        df["instalacion"].astype(str).str.strip().str.lower() + "|" +
        df["tipo_punto"].astype(str).str.strip().str.lower() + "|" +
        df["nombre_punto"].astype(str).str.strip().str.lower() + "|" +
        df["ubicacion"].astype(str).str.strip().str.lower()
    )

    duplicados = df[df.duplicated("clave", keep="first")]

    if duplicados.empty:
        return 0

    ids = duplicados["id"].tolist()

    for punto_id in ids:
        ejecutar("""
            DELETE FROM legionella_puntos
            WHERE id = ?
        """, (int(punto_id),))

    return len(ids)

def obtener_resumen_legionella_espacio(centro, edificio, espacio):
    """
    Resumen seguro de Legionella para el motor inteligente del espacio.
    No modifica datos. Solo lee puntos, tareas, registros e incidencias.
    """

    resumen = {
        "aplica": False,
        "estado": "No aplica",
        "color": "gris",
        "puntos": 0,
        "tareas": 0,
        "incidencias_abiertas": 0,
        "ultimo_control": "",
        "proximo_control": "",
        "diagnostico": [],
        "recomendaciones": [],
    }

    centro = str(centro or "").strip()
    edificio = str(edificio or "").strip()
    espacio = str(espacio or "").strip()

    if not centro or not edificio or not espacio:
        return resumen

    try:
        df_puntos = leer_df("""
            SELECT id, centro, edificio, instalacion, tipo_punto,
                   tipo_control_punto, nombre_punto, ubicacion,
                   ubicacion_exacta, activo
            FROM legionella_puntos
            WHERE centro = ?
              AND edificio = ?
              AND activo = 1
              AND (
                    TRIM(COALESCE(nombre_punto, '')) = ?
                 OR TRIM(COALESCE(ubicacion, '')) = ?
                 OR TRIM(COALESCE(ubicacion_exacta, '')) = ?
              )
            ORDER BY instalacion, nombre_punto
        """, (
            centro,
            edificio,
            espacio,
            espacio,
            espacio,
        ))
    except Exception:
        return resumen

    if df_puntos.empty:
        return resumen

    nombres_puntos = (
        df_puntos["nombre_punto"]
        .dropna()
        .astype(str)
        .str.strip()
        .tolist()
    )

    resumen["aplica"] = True
    resumen["puntos"] = len(df_puntos)

    placeholders = ",".join(["?"] * len(nombres_puntos))

    try:
        df_tareas = leer_df(f"""
            SELECT id, punto, tarea, proxima_fecha, activo
            FROM legionella_tareas
            WHERE centro = ?
              AND edificio = ?
              AND activo = 1
              AND punto IN ({placeholders})
            ORDER BY proxima_fecha ASC
        """, tuple([centro, edificio] + nombres_puntos))
    except Exception:
        df_tareas = pd.DataFrame()

    try:
        df_inc = leer_df(f"""
            SELECT id, punto, tarea, descripcion, estado, prioridad
            FROM legionella_incidencias
            WHERE centro = ?
              AND edificio = ?
              AND LOWER(COALESCE(estado, '')) NOT IN ('cerrada', 'cerrado', 'finalizada', 'finalizado')
              AND punto IN ({placeholders})
            ORDER BY id DESC
        """, tuple([centro, edificio] + nombres_puntos))
    except Exception:
        df_inc = pd.DataFrame()

    try:
        df_reg = leer_df(f"""
            SELECT fecha, punto, tarea, estado, resultado
            FROM legionella_registros
            WHERE centro = ?
              AND edificio = ?
              AND punto IN ({placeholders})
            ORDER BY fecha DESC, id DESC
        """, tuple([centro, edificio] + nombres_puntos))
    except Exception:
        df_reg = pd.DataFrame()

    resumen["tareas"] = 0 if df_tareas.empty else len(df_tareas)
    resumen["incidencias_abiertas"] = 0 if df_inc.empty else len(df_inc)

    if not df_reg.empty:
        resumen["ultimo_control"] = str(df_reg.iloc[0]["fecha"] or "")

    if not df_tareas.empty:
        proxima = str(df_tareas.iloc[0]["proxima_fecha"] or "")
        resumen["proximo_control"] = proxima

    resumen["diagnostico"].append(
        f"Legionella aplica en este espacio: {resumen['puntos']} punto(s) de control."
    )

    if resumen["tareas"] > 0:
        resumen["diagnostico"].append(
            f"{resumen['tareas']} control(es) planificados."
        )
    else:
        resumen["diagnostico"].append(
            "No hay controles planificados para estos puntos."
        )

    if resumen["ultimo_control"]:
        resumen["diagnostico"].append(
            f"Último control registrado: {resumen['ultimo_control']}."
        )

    if resumen["proximo_control"]:
        resumen["diagnostico"].append(
            f"Próximo control previsto: {resumen['proximo_control']}."
        )

    if resumen["incidencias_abiertas"] > 0:
        resumen["estado"] = "Atención"
        resumen["color"] = "rojo"
        resumen["diagnostico"].append(
            f"{resumen['incidencias_abiertas']} incidencia(s) Legionella abierta(s)."
        )
        resumen["recomendaciones"].append(
            "Resolver las incidencias Legionella antes de cerrar el seguimiento del espacio."
        )
    else:
        resumen["estado"] = "Correcto"
        resumen["color"] = "verde"
        resumen["recomendaciones"].append(
            "Mantener la planificación preventiva de Legionella."
        )

    return resumen

def mostrar_panel_inteligente_legionella():
    st.markdown("## 🦠 Centro de Control Sanitario")

    centro_panel = st.selectbox(
        "Centro sanitario",
        ["Todos", "Pearson 22", "Pearson 9"],
        key="legionella_panel_centro"
    )

    centro_motor = None if centro_panel == "Todos" else centro_panel
    panel = construir_panel_sanitario_legionella(centro_motor)

    resumen = panel["resumen"]
    opinion = panel["opinion"]
    semaforo = panel["semaforo"]
    prioridad_hoy = panel["prioridad_hoy"]
    normativa = panel["normativa"]
    temperaturas = panel["temperaturas"]
    planificacion = panel["planificacion"]
    prioridades = panel["prioridades"]
    criticidad = panel["criticidad"]
    estabilidad = panel["estabilidad"]

    color = resumen.get("color", "verde")
    score = resumen.get("score", 0)
    estado_txt = resumen.get("estado", "")

    if color == "rojo":
        estado_icono = "🔴"
        estado_ejecutivo = "Atención sanitaria prioritaria"
        frase_estado = "La instalación requiere actuaciones prioritarias para alcanzar un estado estable."
    elif color == "amarillo":
        estado_icono = "🟠"
        estado_ejecutivo = "Seguimiento sanitario"
        frase_estado = "La instalación está controlada, pero requiere seguimiento preventivo."
    else:
        estado_icono = "🟢"
        estado_ejecutivo = "Instalación estabilizada"
        frase_estado = "La instalación se encuentra en situación estable según los datos registrados."

    if color == "rojo":
        st.error(f"{estado_icono} Estado sanitario · {score}% · {estado_txt}")
    elif color == "amarillo":
        st.warning(f"{estado_icono} Estado sanitario · {score}% · {estado_txt}")
    else:
        st.success(f"{estado_icono} Estado sanitario · {score}% · {estado_txt}")

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Puntos activos", resumen.get("puntos_activos", 0))
    c2.metric("Controles", resumen.get("controles", 0))
    c3.metric("Vencidos", resumen.get("vencidos", 0))
    c4.metric("Incidencias", resumen.get("incidencias", 0))

    c5, c6, c7, c8 = st.columns(4)
    c5.metric("Próximos", resumen.get("proximos", 0))
    c6.metric("Riesgos", resumen.get("riesgos", 0))
    c7.metric("Informes", resumen.get("informes", 0))
    c8.metric("Normativa", f"{resumen.get('normativa', 0)}%")

    # ==================================================
    # TARJETA EJECUTIVA
    # ==================================================
    st.markdown("## 🧠 Opinión técnica")

    with st.container(border=True):

        st.markdown(
            f"""
### {estado_icono} Diagnóstico actual

# {estado_ejecutivo}

**{frase_estado}**
"""
        )

        k1, k2 = st.columns(2)

        with k1:
            st.metric(
                "Índice sanitario",
                f"{score}%",
                help="Valor global calculado por el motor sanitario."
            )
            st.caption("Estado global de la instalación.")

        with k2:
            st.metric(
                "Cobertura normativa",
                f"{resumen.get('normativa', 0)}%",
                help="Cobertura orientativa de puntos, planificación, registros e informes."
            )
            st.caption("Cobertura documental y normativa.")

        st.markdown("---")

        st.markdown("#### 🧠 Valoración técnica")

        parrafos = opinion.get("parrafos", [])

        for p in parrafos[1:4]:
            st.markdown(f"• {p}")

        st.markdown("---")

        if color == "rojo":
            st.error(f"🎯 {opinion.get('conclusion', '')}")
        elif color == "amarillo":
            st.warning(f"🎯 {opinion.get('conclusion', '')}")
        else:
            st.success(f"🎯 {opinion.get('conclusion', '')}")

    # ==================================================
    # SEMÁFORO SANITARIO
    # ==================================================
    st.markdown("## 🚦 Semáforo sanitario")

    cols = st.columns(len(semaforo))

    for col, item in zip(cols, semaforo):
        with col:
            item_color = item.get("color", "verde")
            borde = "#fecaca" if item_color == "rojo" else "#fde68a" if item_color == "amarillo" else "#bbf7d0"
            fondo = "#fff1f2" if item_color == "rojo" else "#fffbeb" if item_color == "amarillo" else "#f0fdf4"

            st.markdown(
                f"""
                <div style="
                    border:1px solid {borde};
                    border-radius:16px;
                    padding:16px;
                    text-align:center;
                    background:{fondo};
                    min-height:150px;
                ">
                    <div style="font-size:30px;">{item.get("icono", "🟢")}</div>
                    <b>{item.get("nombre", "")}</b><br>
                    <span style="font-size:13px;">{item.get("estado", "")}</span><br><br>
                    <b style="font-size:22px;">{item.get("score", 0)}%</b>
                    <br>
                    <span style="font-size:12px;">{item.get("mensaje", "")}</span>
                </div>
                """,
                unsafe_allow_html=True
            )

    # ==================================================
    # CORAZÓN DEL SISTEMA
    # ==================================================
    st.markdown("## 🎯 Si hoy solo hicieras una cosa...")

    with st.container(border=True):
        if prioridad_hoy:
            st.markdown(
                f"""
### ⭐ Actuación recomendada

# {prioridad_hoy.get('titulo', '-')}

📍 **{prioridad_hoy.get('centro', '')}**  
🏢 **{prioridad_hoy.get('edificio', '')}**

---
"""
            )

            st.markdown(f"**Motivo:** {prioridad_hoy.get('motivo', '')}")

            if prioridad_hoy.get("descripcion"):
                st.markdown(f"**Detalle:** {prioridad_hoy.get('descripcion', '')}")

            st.info(f"**Acción recomendada:** {prioridad_hoy.get('accion', '')}")

            st.caption("Esta actuación es la que el motor considera más importante ahora mismo.")
        else:
            st.success("No hay una actuación sanitaria prioritaria en este momento.")
            st.caption("Mantener seguimiento preventivo y planificación activa.")

    # ==================================================
    # DETALLES DESPLEGABLES
    # ==================================================
    with st.expander("📋 Matriz normativa / cobertura documental", expanded=False):
        if normativa.get("color") == "rojo":
            st.error(f"{normativa.get('estado')} · {normativa.get('score')}%")
        elif normativa.get("color") == "amarillo":
            st.warning(f"{normativa.get('estado')} · {normativa.get('score')}%")
        else:
            st.success(f"{normativa.get('estado')} · {normativa.get('score')}%")

        for item in normativa.get("matriz", []):
            icono = "✅" if item.get("ok") else "⚠️"
            st.markdown(f"{icono} **{item.get('codigo')} · {item.get('titulo')}**")
            st.caption(item.get("evidencia", ""))

        if normativa.get("recomendaciones"):
            st.markdown("#### Recomendaciones")
            for r in normativa.get("recomendaciones", []):
                st.markdown(f"• {r}")

        st.info(normativa.get("nota", ""))

    with st.expander("🌡️ Temperaturas y planificación", expanded=False):
        st.markdown(f"**Temperaturas:** {temperaturas.get('estado')} · {temperaturas.get('score')}%")
        st.caption(temperaturas.get("mensaje", ""))

        for motivo in temperaturas.get("motivos", []):
            st.markdown(f"• {motivo}")

        st.markdown("---")

        st.markdown(f"**Planificación:** {planificacion.get('estado')} · {planificacion.get('score')}%")
        st.caption(planificacion.get("mensaje", ""))

        for motivo in planificacion.get("motivos", []):
            st.markdown(f"• {motivo}")

    with st.expander("🔥 Prioridades sanitarias", expanded=False):
        if not prioridades:
            st.success("No hay prioridades críticas en este momento.")
        else:
            for i, p in enumerate(prioridades, start=1):
                st.markdown(
                    f"🔴 **{i}. {p.get('tipo', '')}** · "
                    f"{p.get('centro', '')} · {p.get('edificio', '')} · {p.get('punto', '')}"
                )
                st.caption(p.get("descripcion", ""))
                st.info(p.get("accion", ""))

    with st.expander("🧬 Puntos con mayor criticidad", expanded=False):
        if not criticidad:
            st.success("No hay puntos críticos detectados.")
        else:
            for p in criticidad:
                st.markdown(
                    f"**{p.get('punto', '-')}** · "
                    f"{p.get('nivel', '-')} · {p.get('score', 0)}/100"
                )
                st.caption(
                    f"{p.get('centro', '')} · "
                    f"{p.get('edificio', '')} · "
                    f"{p.get('instalacion', '')}"
                )

    with st.expander("📈 Estabilidad de puntos", expanded=False):
        if not estabilidad:
            st.info("Todavía no hay histórico suficiente para valorar estabilidad.")
        else:
            for p in estabilidad:
                st.markdown(
                    f"**{p.get('punto', '-')}** · "
                    f"{p.get('estado', '-')} · {p.get('score', 0)}%"
                )
                st.caption(p.get("mensaje", ""))

    st.markdown("---")

def asegurar_estructura_ui_legionella_una_vez():
    """Asegura tablas/columnas solo una vez por proceso de Streamlit."""
    global _ESTRUCTURA_UI_LEGIONELLA_ASEGURADA

    if _ESTRUCTURA_UI_LEGIONELLA_ASEGURADA:
        return

    asegurar_columnas_planificacion_legionella()
    asegurar_columnas_planta_legionella()
    asegurar_columnas_clasificacion_legionella()
    asegurar_tabla_informes_legionella()
    asegurar_columna_foto_legionella()
    asegurar_tabla_correctivos_legionella()
    asegurar_columnas_plano_legionella()
    asegurar_columna_valor3_legionella()
    asegurar_columna_valor4_legionella()

    _ESTRUCTURA_UI_LEGIONELLA_ASEGURADA = True


def pantalla_legionella():
    asegurar_estructura_ui_legionella_una_vez()
    corregir_consignas_solares()

    try:
        asegurar_ruta_semanal_purgas_p9()
    except Exception as e:
        print(
            f"[LEGIONELLA] No se pudo asegurar la ruta semanal "
            f"de purgas P9: {type(e).__name__}: {e}"
        )

    # puntos_creados = sembrar_puntos_si_vacio()

    # if puntos_creados:
    #     st.success(f"Se han creado {puntos_creados} puntos automáticos de Legionella que faltaban.")

    ots_creadas, mensaje = generar_ots_legionella_si_toca()

    if ots_creadas > 0:
        st.success(mensaje)
    else:
        st.info(mensaje)

    st.subheader("💧 Legionella")

    st.markdown("### 🧠 Centro de Control Sanitario")
    st.caption(
        "El motor sanitario analiza puntos, planificación, registros, "
        "incidencias, informes, criticidad y estabilidad. Para acelerar "
        "la entrada se calcula solo cuando lo solicitas."
    )

    panel_cargado = bool(
        st.session_state.get("legionella_panel_sanitario_cargado", False)
    )

    c_panel1, c_panel2 = st.columns([3, 1])

    with c_panel1:
        if not panel_cargado:
            if st.button(
                "🧠 Cargar Centro de Control Sanitario",
                type="primary",
                use_container_width=True,
                key="cargar_panel_sanitario_legionella",
            ):
                st.session_state["legionella_panel_sanitario_cargado"] = True
                st.rerun()
        else:
            st.success("Centro de Control Sanitario cargado.")

    with c_panel2:
        if panel_cargado:
            if st.button(
                "⚡ Ocultar",
                use_container_width=True,
                key="ocultar_panel_sanitario_legionella",
            ):
                st.session_state["legionella_panel_sanitario_cargado"] = False
                st.rerun()

    if panel_cargado:
        mostrar_panel_inteligente_legionella()

    st.markdown("### 🗺️ Planos de puntos de control")

    centro_plano = (
        st.session_state.get("legionella_panel_centro", "Todos")
        if panel_cargado
        else "Todos"
    )
    
    planos_legionella = {
        "Pearson 22": {
            "ruta": Path("assets/planos_legionella/Puntos_control_legionela.pdf"),
            "nombre": "Puntos_control_legionela.pdf",
            "texto": "Plano general Pearson 22 con puntos AFS, ACS y muestras.",
        },
        "Pearson 9": {
            "ruta": Path("assets/planos_legionella/Puntos_control_legionela_Pearson_9_v2.pdf"),
            "nombre": "Puntos_control_legionela_Pearson_9_v2.pdf",
            "texto": "Plano general Pearson 9 con puntos AFS, ACS y muestras.",
        },
    }
    
    def mostrar_boton_plano(datos):
        ruta = datos["ruta"]
    
        if ruta.exists():
            with open(ruta, "rb") as f:
                st.download_button(
                    f"📄 Abrir plano Legionella · {centro_plano}",
                    data=f.read(),
                    file_name=datos["nombre"],
                    mime="application/pdf",
                    use_container_width=True
                )
    
            st.info(datos["texto"])
        else:
            st.warning(f"No se encuentra el plano: {ruta}")
    
    
    if centro_plano in planos_legionella:
        mostrar_boton_plano(planos_legionella[centro_plano])
    
    else:
        col1, col2 = st.columns(2)
    
        with col1:
            datos = planos_legionella["Pearson 22"]
            ruta = datos["ruta"]
    
            if ruta.exists():
                with open(ruta, "rb") as f:
                    st.download_button(
                        "📄 Abrir plano Pearson 22",
                        data=f.read(),
                        file_name=datos["nombre"],
                        mime="application/pdf",
                        use_container_width=True
                    )
    
        with col2:
            datos = planos_legionella["Pearson 9"]
            ruta = datos["ruta"]
    
            if ruta.exists():
                with open(ruta, "rb") as f:
                    st.download_button(
                        "📄 Abrir plano Pearson 9",
                        data=f.read(),
                        file_name=datos["nombre"],
                        mime="application/pdf",
                        use_container_width=True
                    )
    
        st.info(
            "Selecciona un centro en el panel sanitario para mostrar "
            "directamente su plano."
        )

    with st.expander("🛡️ Mantenimiento de datos Legionella", expanded=False):
        st.caption(
            "Herramientas de mantenimiento seguro. "
            "No modifican históricos ni OT ya creadas."
        )

        if st.button(
            "🧭 Sincronizar Anexo Servicios P9 con catálogo",
            use_container_width=True,
            key="leg_sync_anexo_p9_catalogo",
        ):
            try:
                normalizados, espacios_creados, _ = sincronizar_puntos_anexo_p9_catalogo()
                st.success(
                    "Sincronización finalizada · "
                    f"{normalizados} punto(s) normalizado(s) · "
                    f"{espacios_creados} espacio(s) asegurado(s) en catálogo."
                )
                st.rerun()
            except Exception as e:
                st.error(f"No se pudo sincronizar el Anexo Servicios P9: {e}")

        st.markdown("---")

        if st.button("🧹 Limpiar registros inválidos (None)", use_container_width=True):
            try:
                registros_borrados, incidencias_borradas = limpiar_registros_invalidos_legionella()
                st.success(
                    f"Limpieza finalizada. Registros eliminados: {registros_borrados}. "
                    f"Incidencias eliminadas: {incidencias_borradas}."
                )
                st.rerun()
            except Exception as e:
                st.error(f"Error al limpiar registros inválidos: {e}")

    st.caption("Control ACS / AFCH · temperaturas · cloro · purgas · incidencias · histórico")

    tab1, tab2, tab3, tab4, tab5, tab6, tab7, tab8 = st.tabs(
        [
            "📋 Registrar control",
            "🗓️ Planificación",
            "⚙️ Puntos",
            "📁 Informes externos",
            "📅 Próximos / estado",
            "📚 Histórico",
            "🚨 Incidencias",
            "📄 Informe",
       ]
    )

    with tab1:
        st.markdown("### Nuevo control")

        with st.expander("🚿 Ruta semanal P9 · purgas de puntos de poco uso", expanded=False):
            st.caption(
                "Ruta específica semanal. Solo confirma las purgas de AFS-04 y AFS-08. "
                "Los controles AFS mensuales de ambos puntos siguen independientes."
            )

            puntos_ruta = obtener_puntos_ruta_semanal_p9()

            if len(puntos_ruta) != 2:
                st.warning(
                    "No se han localizado los dos puntos activos AFS-04 y AFS-08 "
                    "en Pearson 9."
                )
            else:
                nombres_ruta = {
                    "AFS-04": next(
                        (
                            str(p.get("nombre_punto") or "")
                            for p in puntos_ruta
                            if "AFS-04" in str(p.get("nombre_punto") or "").upper()
                        ),
                        "AFS-04",
                    ),
                    "AFS-08": next(
                        (
                            str(p.get("nombre_punto") or "")
                            for p in puntos_ruta
                            if "AFS-08" in str(p.get("nombre_punto") or "").upper()
                        ),
                        "AFS-08",
                    ),
                }

                purga_afs04 = st.checkbox(
                    f"Purga realizada · {nombres_ruta['AFS-04']}",
                    key="ruta_p9_purga_afs04",
                )

                purga_afs08 = st.checkbox(
                    f"Purga realizada · {nombres_ruta['AFS-08']}",
                    key="ruta_p9_purga_afs08",
                )

                fecha_ruta = st.date_input(
                    "Fecha de la ruta",
                    value=date.today(),
                    key="ruta_p9_fecha",
                )

                operario_ruta = st.selectbox(
                    "Operario ruta",
                    OPERARIOS,
                    index=OPERARIOS.index("Luis Lozano"),
                    key="ruta_p9_operario",
                )

                if operario_ruta == "Otro":
                    operario_ruta = st.text_input(
                        "Nombre operario",
                        key="ruta_p9_operario_otro",
                    )

                observaciones_ruta = st.text_area(
                    "Observaciones de la ruta",
                    key="ruta_p9_observaciones",
                )

                if st.button(
                    "💾 Guardar ruta semanal P9",
                    type="primary",
                    use_container_width=True,
                    key="guardar_ruta_semanal_p9",
                ):
                    estado_ruta, resultado_ruta = registrar_ruta_semanal_purgas_p9(
                        fecha_ruta.strftime("%Y-%m-%d"),
                        operario_ruta,
                        purga_afs04,
                        purga_afs08,
                        observaciones_ruta,
                    )

                    if estado_ruta == "OK":
                        st.success(f"✅ {resultado_ruta}")
                        st.rerun()
                    else:
                        st.error(resultado_ruta)

        st.markdown("---")

        centros = list(CENTROS.keys())
        centro = st.selectbox("Centro", centros)

        zonas_df = leer_df(
            """
            SELECT DISTINCT edificio
            FROM legionella_puntos
            WHERE centro = ?
              AND activo = 1
              AND edificio IS NOT NULL
              AND TRIM(edificio) <> ''
            ORDER BY edificio
            """,
            (centro,),
        )

        if zonas_df.empty:
            st.warning(
                "No hay zonas con puntos de Legionella activos para este centro."
            )
            edificio = None
            puntos_df = pd.DataFrame()

        else:
            edificios = (
                zonas_df["edificio"]
                .dropna()
                .astype(str)
                .str.strip()
                .drop_duplicates()
                .tolist()
            )

            edificio = st.selectbox(
                "Edificio / zona",
                edificios,
                key="leg_registro_edificio"
            )

            puntos_df = leer_df(
                """
                SELECT *
                FROM legionella_puntos
                WHERE centro = ?
                  AND edificio = ?
                  AND activo = 1
                ORDER BY instalacion, nombre_punto
                """,
                (centro, edificio),
            )

        if puntos_df.empty:
            st.warning("No hay puntos de control dados de alta. Ve a la pestaña ⚙️ Puntos y crea el primero.")

        else:
            punto_nombre = st.selectbox(
                "Punto de control",
                puntos_df["nombre_punto"].dropna().astype(str).tolist()
            )

            df_filtrado = puntos_df[
                puntos_df["nombre_punto"].astype(str) == str(punto_nombre)
            ]

            if df_filtrado.empty:
                st.error("No se ha encontrado el punto de control. Revisa configuración.")

            else:
                punto = df_filtrado.iloc[0].to_dict()
                tipo_punto = punto["tipo_punto"]
                tipo_control_punto = punto.get("tipo_control_punto", "")

                tareas = tareas_por_tipo_punto(tipo_punto, tipo_control_punto)

                # Añadir también las tareas especiales activas que estén
                # realmente planificadas para este punto.
                try:
                    df_tareas_planificadas_punto = leer_df(
                        """
                        SELECT DISTINCT tarea
                        FROM legionella_tareas
                        WHERE centro = ?
                          AND edificio = ?
                          AND punto = ?
                          AND activo = 1
                          AND tarea IS NOT NULL
                          AND TRIM(COALESCE(tarea, '')) <> ''
                        ORDER BY tarea
                        """,
                        (
                            centro,
                            edificio,
                            punto_nombre,
                        ),
                    )

                    if not df_tareas_planificadas_punto.empty:
                        for tarea_planificada in (
                            df_tareas_planificadas_punto["tarea"]
                            .dropna()
                            .astype(str)
                            .str.strip()
                            .tolist()
                        ):
                            if tarea_planificada not in tareas:
                                tareas.append(tarea_planificada)

                except Exception as e:
                    print(
                        f"[LEGIONELLA] No se pudieron cargar tareas planificadas "
                        f"del punto {punto_nombre}: {type(e).__name__}: {e}"
                    )

                tarea = st.selectbox("Tarea", tareas)

                valor_4 = None
                valor_3 = None
                valor_2 = None
                purga_realizada = False
                purga_solar = ""
                resultado_purga_solar = ""
                aireador_limpio = False
                revision_visual_ok = False
                fuga_ok = False
                cabezal_ok = False
                regulacion_ok = False
                accesible_ok = False
                temperatura_acs = None

                acumulador_estado_general_ok = False
                acumulador_sin_fugas = False
                acumulador_sin_corrosion = False
                acumulador_sin_incrustaciones = False
                acumulador_aislamiento_ok = False
                acumulador_conexiones_ok = False

                if tarea == "Temperatura acumulador":
                    tipo_control = "Temperatura acumulador"
                    unidad = "ºC"
                    valor = st.number_input("Temperatura acumulador ºC", min_value=0.0, max_value=100.0, value=60.0, step=0.1)

                elif tarea == "Temperatura impulsión ACS":
                    tipo_control = "Temperatura impulsión ACS"
                    unidad = "ºC"
                    valor = st.number_input("Temperatura impulsión ACS ºC", min_value=0.0, max_value=100.0, value=55.0, step=0.1)

                elif tarea == "Temperatura retorno":
                    tipo_control = "Temperatura retorno"
                    unidad = "ºC"
                    valor = st.number_input("Temperatura retorno ºC", min_value=0.0, max_value=100.0, value=50.0, step=0.1)

                elif tarea == "Temperatura punto terminal":
                    tipo_control = "Temperatura punto terminal"
                    unidad = "ºC"
                    valor = st.number_input("Temperatura ºC", min_value=0.0, max_value=100.0, value=45.0, step=0.1)

                elif tarea == "Control sala ACS":
                    tipo_control = "Control sala ACS"
                    unidad = "ºC"

                    st.markdown("#### 🔥 Control sala ACS")

                    valor = st.number_input(
                        "Temperatura acumulador ºC",
                        value=60.0,
                        step=0.1,
                        key=f"sala_acs_acumulador_{centro}_{edificio}"
                    )

                    valor_2 = st.number_input(
                        "Temperatura impulsión ACS ºC",
                        value=50.0,
                        step=0.1,
                        key=f"sala_acs_impulsion_{centro}_{edificio}"
                    )

                    if centro == "Pearson 9":
                        valor_3 = None

                        st.info(
                            "Pearson 9: esta instalación no dispone de retorno principal "
                            "antes de la mezcla. RT-01 y RT-02 pertenecen al circuito "
                            "mezclado de duchas y se controlan por separado."
                        )

                    else:
                        valor_3 = st.number_input(
                            "Temperatura retorno ACS ºC",
                            value=50.0,
                            step=0.1,
                            key=f"sala_acs_retorno_{centro}_{edificio}"
                        )

                elif tarea == "Control válvula termostática":
                    tipo_control = "Control válvula termostática"
                    unidad = "ºC"
                    valor = st.number_input("Temperatura entrada ACS a válvula ºC", min_value=0.0, max_value=100.0, value=60.0, step=0.1)
                    valor_2 = st.number_input("Temperatura salida mezclada ºC", min_value=0.0, max_value=100.0, value=45.0, step=0.1)

                    fuga_ok = st.checkbox("Sin fugas")
                    cabezal_ok = st.checkbox("Cabezal termostático correcto")
                    regulacion_ok = st.checkbox("Regulación estable")
                    accesible_ok = st.checkbox("Acceso revisado / falso techo cerrado correctamente")

                elif tarea == "Control circuito duchas mezclado":
                    tipo_control = "Control circuito duchas mezclado"
                    unidad = "ºC"

                    st.markdown("#### 🚿 Circuito mezclado de duchas")
                    st.caption(
                        "RT-01 y RT-02 son retornos posteriores a válvulas mezcladoras. "
                        "No se aplica automáticamente la consigna general de retorno ACS de 50 ºC."
                    )

                    valor = st.number_input(
                        "VMT-01 · Salida mezclada duchas chicas ºC",
                        min_value=0.0, max_value=100.0, value=45.0, step=0.1,
                        key="circuito_duchas_vmt01"
                    )
                    valor_2 = st.number_input(
                        "RT-01 · Retorno duchas chicas ºC",
                        min_value=0.0, max_value=100.0, value=42.0, step=0.1,
                        key="circuito_duchas_rt01"
                    )
                    valor_3 = st.number_input(
                        "VMT-02 · Salida mezclada duchas chicos ºC",
                        min_value=0.0, max_value=100.0, value=45.0, step=0.1,
                        key="circuito_duchas_vmt02"
                    )
                    valor_4 = st.number_input(
                        "RT-02 · Retorno duchas chicos ºC",
                        min_value=0.0, max_value=100.0, value=42.0, step=0.1,
                        key="circuito_duchas_rt02"
                    )

                    c_dt1, c_dt2 = st.columns(2)
                    c_dt1.metric("ΔT chicas", f"{float(valor) - float(valor_2):.1f} ºC")
                    c_dt2.metric("ΔT chicos", f"{float(valor_3) - float(valor_4):.1f} ºC")

                elif tarea == "Choque térmico":
                    tipo_control = "Choque térmico"
                    unidad = "ºC / min"

                    st.markdown("#### ♨️ Desinfección térmica ACS")
                    st.caption(
                        "Registro del tratamiento térmico: temperatura del acumulador, "
                        "tiempo mantenido y comprobación en puntos terminales."
                    )

                    valor = st.number_input(
                        "Temperatura alcanzada en acumulador ºC",
                        min_value=0.0,
                        max_value=100.0,
                        value=70.0,
                        step=0.1,
                        key="choque_temperatura_acumulador"
                    )

                    valor_2 = st.number_input(
                        "Tiempo mantenido a 70 ºC o más (minutos)",
                        min_value=0,
                        max_value=600,
                        value=120,
                        step=5,
                        key="choque_minutos_70"
                    )

                    valor_3 = st.number_input(
                        "Temperatura mínima comprobada en puntos terminales ºC",
                        min_value=0.0,
                        max_value=100.0,
                        value=60.0,
                        step=0.1,
                        key="choque_temperatura_terminal"
                    )

                    choque_terminales_5_min = st.checkbox(
                        "Puntos terminales mantenidos abiertos al menos 5 minutos "
                        "después de alcanzar 60 ºC",
                        value=False,
                        key="choque_terminales_5_min"
                    )

                elif tarea == "Control depósitos solares":
                    tipo_control = "Control depósitos solares"
                    unidad = "ºC"

                    st.markdown("#### ☀️ Control conjunto de depósitos solares")
                    st.caption(
                        "Este control registra únicamente las temperaturas. "
                        "La purga de fondo se registra en la tarea semanal "
                        "independiente «Purga»."
                    )

                    valor = st.number_input(
                        "Temperatura depósito solar 1 ºC",
                        min_value=0.0,
                        max_value=100.0,
                        value=45.0,
                        step=0.1,
                        key="temperatura_deposito_solar_1"
                    )

                    valor_2 = st.number_input(
                        "Temperatura depósito solar 2 ºC",
                        min_value=0.0,
                        max_value=100.0,
                        value=45.0,
                        step=0.1,
                        key="temperatura_deposito_solar_2"
                    )

                    valor_3 = abs(float(valor) - float(valor_2))

                    st.metric(
                        "Diferencia entre depósitos",
                        f"{valor_3:.1f} ºC"
                    )

                    if valor_3 <= 5:
                        st.success("🟢 Diferencia térmica normal")
                    elif valor_3 <= 10:
                        st.warning("🟡 Diferencia térmica a revisar")
                    else:
                        st.error("🔴 Diferencia térmica elevada")

                elif tarea == "Control AFS":
                    tipo_control = "Control AFS"
                    unidad = "ºC / mg/L"
                    valor = st.number_input("Temperatura AFS ºC", min_value=0.0, max_value=50.0, value=18.0, step=0.1)
                    valor_2 = st.number_input("Cloro residual libre mg/L", min_value=0.0, max_value=5.0, value=0.5, step=0.01)

                    purga_realizada = st.checkbox("Purga realizada")
                    aireador_limpio = st.checkbox("Aireador limpio/desinfectado")
                    revision_visual_ok = st.checkbox("Revisión visual correcta")

                elif tarea == "Control punto terminal completo":
                    tipo_control = "Control punto terminal completo"
                    unidad = "Control completo"

                    temperatura_afs = st.number_input("Temperatura AFS ºC", min_value=0.0, max_value=50.0, value=18.0, step=0.1)
                    cloro_residual = st.number_input("Cloro residual libre mg/L", min_value=0.0, max_value=5.0, value=0.5, step=0.01)
                    temperatura_acs = st.number_input("Temperatura ACS terminal ºC", min_value=0.0, max_value=100.0, value=50.0, step=0.1)

                    purga_realizada = st.checkbox("Purga realizada")
                    aireador_limpio = st.checkbox("Aireador limpio/desinfectado")
                    revision_visual_ok = st.checkbox("Revisión visual correcta")

                    valor = temperatura_afs
                    valor_2 = cloro_residual
                    valor_3 = temperatura_acs

                elif tarea == "Control ACS terminal":
                    es_terminal_mezclado = (
                        str(tipo_control_punto or "").strip()
                        == "ACS terminal mezclada"
                    )

                    tipo_control = (
                        "Control ACS terminal mezclado"
                        if es_terminal_mezclado
                        else "Control ACS terminal"
                    )

                    unidad = "ºC"

                    if es_terminal_mezclado:
                        st.markdown("#### 🚿 Terminal ACS después de mezcla")
                        st.caption(
                            "Este punto está aguas abajo de una válvula mezcladora. "
                            "La temperatura se registra como dato del terminal, "
                            "sin aplicar automáticamente la consigna general de 50 ºC."
                        )

                    valor = st.number_input(
                        "Temperatura ACS terminal ºC",
                        min_value=0.0,
                        max_value=100.0,
                        value=45.0 if es_terminal_mezclado else 50.0,
                        step=0.1,
                        key=f"acs_terminal_{centro}_{edificio}_{punto_nombre}"
                    )

                    purga_realizada = st.checkbox(
                        "Purga realizada",
                        key=f"purga_acs_terminal_{centro}_{edificio}_{punto_nombre}"
                    )

                    if str(tipo_punto or "").strip().lower() == "ducha":
                        aireador_limpio = st.checkbox(
                            "Cabezal de ducha limpio/desinfectado",
                            key=f"cabezal_acs_terminal_{centro}_{edificio}_{punto_nombre}"
                        )
                    else:
                        aireador_limpio = st.checkbox(
                            "Aireador limpio/desinfectado",
                            key=f"aireador_acs_terminal_{centro}_{edificio}_{punto_nombre}"
                        )

                    revision_visual_ok = st.checkbox(
                        "Revisión visual correcta",
                        key=f"revision_acs_terminal_{centro}_{edificio}_{punto_nombre}"
                    )

                elif tarea == "Cloro residual":
                    tipo_control = "Cloro residual"
                    unidad = "mg/L"
                    valor = st.number_input("Cloro residual libre mg/L", min_value=0.0, max_value=5.0, value=0.5, step=0.01)

                elif tarea == "Revisión trimestral acumulador ACS":
                    tipo_control = "Revisión trimestral acumulador ACS"
                    unidad = "OK/KO"

                    st.markdown("#### 🔧 Revisión trimestral acumulador ACS")
                    st.caption(
                        "Revisión del estado físico y de conservación del acumulador. "
                        "La purga semanal se controla en una tarea independiente."
                    )

                    acumulador_estado_general_ok = st.checkbox(
                        "Estado exterior general correcto",
                        key=f"rev_trim_estado_{centro}_{edificio}_{punto_nombre}"
                    )
                    acumulador_sin_fugas = st.checkbox(
                        "Sin fugas visibles",
                        key=f"rev_trim_fugas_{centro}_{edificio}_{punto_nombre}"
                    )
                    acumulador_sin_corrosion = st.checkbox(
                        "Sin corrosión visible",
                        key=f"rev_trim_corrosion_{centro}_{edificio}_{punto_nombre}"
                    )
                    acumulador_sin_incrustaciones = st.checkbox(
                        "Sin incrustaciones o deterioro visible",
                        key=f"rev_trim_incrustaciones_{centro}_{edificio}_{punto_nombre}"
                    )
                    acumulador_aislamiento_ok = st.checkbox(
                        "Aislamiento exterior en buen estado",
                        key=f"rev_trim_aislamiento_{centro}_{edificio}_{punto_nombre}"
                    )
                    acumulador_conexiones_ok = st.checkbox(
                        "Conexiones, válvulas y elementos accesibles en buen estado",
                        key=f"rev_trim_conexiones_{centro}_{edificio}_{punto_nombre}"
                    )

                    valor = 1 if all([
                        acumulador_estado_general_ok,
                        acumulador_sin_fugas,
                        acumulador_sin_corrosion,
                        acumulador_sin_incrustaciones,
                        acumulador_aislamiento_ok,
                        acumulador_conexiones_ok,
                    ]) else 0

                    if valor == 1:
                        st.success("✅ Revisión visual del acumulador correcta")
                    else:
                        st.warning(
                            "⚠️ La revisión quedará con incidencia mientras exista "
                            "algún punto sin confirmar."
                        )

                elif tarea == "Revisión visual":
                    tipo_control = "Revisión visual"
                    unidad = "OK/KO"
                    correcto = st.radio("Resultado revisión visual", ["Correcto", "Deficiente"], horizontal=True)
                    valor = 1 if correcto == "Correcto" else 0

                else:
                    tipo_control = tarea
                    unidad = "Realizado/No realizado"
                    realizado = st.radio("Resultado", ["Realizado", "No realizado"], horizontal=True)
                    valor = 1 if realizado == "Realizado" else 0

                fecha_registro = st.date_input("Fecha del control", value=date.today())
                operario_auto = operario_por_centro(centro)
                indice_operario = OPERARIOS.index(operario_auto) if operario_auto in OPERARIOS else 0

                operario = st.selectbox(
                    "Operario",
                    OPERARIOS,
                    index=indice_operario,
                    key=f"legionella_operario_{centro}"
                )

                if operario == "Otro":
                    operario = st.text_input("Nombre operario")

                observaciones = st.text_area("Observaciones")

                foto = st.file_uploader(
                    "Foto control Legionella",
                    type=["jpg", "jpeg", "png"],
                    key="foto_legionella"
                )

                foto_bytes = None
                foto_error = False
                ruta_foto = ""

                if tarea != "Choque térmico":
                    choque_terminales_5_min = True

                if foto is not None:
                    if foto.size > 5 * 1024 * 1024:
                        st.warning("La foto supera 5 MB")
                        foto_error = True
                    else:
                        foto_bytes = foto.getvalue()
                        st.image(foto_bytes, caption="Foto control Legionella", use_container_width=True)

                if st.button("Guardar control Legionella", type="primary"):
                    if foto_error:
                        st.error("La foto es demasiado grande.")

                    elif tarea == "Choque térmico" and not choque_terminales_5_min:
                        st.error(
                            "No se puede cerrar el choque térmico: confirma primero "
                            "que los puntos terminales se mantuvieron abiertos al menos "
                            "5 minutos después de alcanzar 60 ºC."
                        )

                    else:
                        if foto_bytes is not None:
                            try:
                                carpeta = Path("uploads/legionella")
                                carpeta.mkdir(parents=True, exist_ok=True)

                                extension = foto.name.split(".")[-1].lower()
                                nombre_foto = f"{centro}_{edificio}_{punto_nombre}_{tarea}"
                                nombre_foto = nombre_foto.replace("/", "_").replace("\\", "_").replace(" ", "_")
                                ruta_foto = str(carpeta / f"{nombre_foto}.{extension}")

                                with open(ruta_foto, "wb") as f:
                                    f.write(foto_bytes)

                            except Exception as e:
                                st.error(f"Error guardando foto: {e}")
                                ruta_foto = ""

                        observaciones_finales = observaciones or ""
                        if tarea == "Control sala ACS":
                            datos_sala = [
                                f"Temperatura acumulador: {float(valor):.1f} ºC",
                                f"Temperatura impulsión ACS: {float(valor_2):.1f} ºC",
                            ]

                            if valor_3 is not None:
                                datos_sala.append(
                                    f"Temperatura retorno ACS: {float(valor_3):.1f} ºC"
                                )
                            else:
                                datos_sala.append(
                                    "Sin retorno principal en esta instalación"
                                )

                            observaciones_finales = (
                                observaciones_finales
                                + "\nControl sala ACS: "
                                + " | ".join(datos_sala)
                            ).strip()

                        if tarea == "Control circuito duchas mezclado":
                            delta_chicas = float(valor) - float(valor_2)
                            delta_chicos = float(valor_3) - float(valor_4)

                            datos_circuito = [
                                f"VMT-01 salida chicas: {float(valor):.1f} ºC",
                                f"RT-01 retorno chicas: {float(valor_2):.1f} ºC",
                                f"ΔT chicas: {delta_chicas:.1f} ºC",
                                f"VMT-02 salida chicos: {float(valor_3):.1f} ºC",
                                f"RT-02 retorno chicos: {float(valor_4):.1f} ºC",
                                f"ΔT chicos: {delta_chicos:.1f} ºC",
                                "Retornos posteriores a mezcla: sin consigna general de 50 ºC",
                            ]

                            observaciones_finales = (
                                observaciones_finales
                                + "\nCircuito mezclado duchas: "
                                + " | ".join(datos_circuito)
                            ).strip()

                        if tarea == "Choque térmico":
                            datos_choque = [
                                f"Temperatura acumulador: {float(valor):.1f} ºC",
                                f"Tiempo a ≥70 ºC: {int(valor_2)} min",
                                f"Temperatura mínima terminal: {float(valor_3):.1f} ºC",
                                "Terminales ≥60 ºC abiertos ≥5 min: Sí",
                            ]

                            observaciones_finales = (
                                observaciones_finales
                                + "\nDesinfección térmica: "
                                + " | ".join(datos_choque)
                            ).strip()

                        if tarea == "Control depósitos solares":
                            datos_solares = [
                                f"Temperatura depósito solar 1: {valor:.1f} ºC",
                                f"Temperatura depósito solar 2: {valor_2:.1f} ºC",
                                f"Diferencia térmica: {valor_3:.1f} ºC",
                                "Purga de fondo: controlada en tarea semanal independiente",
                            ]

                            observaciones_finales = (
                                observaciones_finales
                                + "\nControl depósitos solares: "
                                + " | ".join(datos_solares)
                            ).strip()

                        if tarea in ["Control AFS", "Control ACS terminal", "Control punto terminal completo"]:
                            etiqueta_limpieza = (
                                "Cabezal de ducha limpio/desinfectado"
                                if str(tipo_punto or "").strip().lower() == "ducha"
                                else "Aireador limpio/desinfectado"
                            )

                            checklist = [
                                "Purga realizada: Sí" if purga_realizada else "Purga realizada: No",
                                (
                                    f"{etiqueta_limpieza}: Sí"
                                    if aireador_limpio
                                    else f"{etiqueta_limpieza}: No"
                                ),
                                "Revisión visual correcta: Sí" if revision_visual_ok else "Revisión visual correcta: No",
                            ]

                            if tarea == "Control punto terminal completo":
                                checklist.append(
                                    f"Temperatura ACS terminal: {temperatura_acs} ºC"
                                )

                            if (
                                tarea == "Control ACS terminal"
                                and tipo_control == "Control ACS terminal mezclado"
                            ):
                                checklist.append(
                                    "Terminal alimentado por circuito mezclado: Sí"
                                )
                                checklist.append(
                                    "Sin aplicación automática de consigna general 50 ºC"
                                )

                            observaciones_finales = (
                                observaciones_finales
                                + "\nChecklist: "
                                + " | ".join(checklist)
                            ).strip()

                        if tarea == "Revisión trimestral acumulador ACS":
                            checklist_acumulador = [
                                "Estado exterior general: Correcto"
                                if acumulador_estado_general_ok
                                else "Estado exterior general: Deficiencia",

                                "Fugas visibles: No"
                                if acumulador_sin_fugas
                                else "Fugas visibles: Sí / revisar",

                                "Corrosión visible: No"
                                if acumulador_sin_corrosion
                                else "Corrosión visible: Sí / revisar",

                                "Incrustaciones/deterioro visible: No"
                                if acumulador_sin_incrustaciones
                                else "Incrustaciones/deterioro visible: Sí / revisar",

                                "Aislamiento exterior: Correcto"
                                if acumulador_aislamiento_ok
                                else "Aislamiento exterior: Revisar",

                                "Conexiones/válvulas accesibles: Correctas"
                                if acumulador_conexiones_ok
                                else "Conexiones/válvulas accesibles: Revisar",

                                "Purga semanal: controlada en tarea independiente",
                            ]

                            observaciones_finales = (
                                observaciones_finales
                                + "\nRevisión trimestral acumulador ACS: "
                                + " | ".join(checklist_acumulador)
                            ).strip()

                        if tarea == "Control válvula termostática":
                            checklist = [
                                "Sin fugas: Sí" if fuga_ok else "Sin fugas: No",
                                "Cabezal correcto: Sí" if cabezal_ok else "Cabezal correcto: No",
                                "Regulación estable: Sí" if regulacion_ok else "Regulación estable: No",
                                "Acceso revisado: Sí" if accesible_ok else "Acceso revisado: No",
                                f"Entrada ACS válvula: {valor} ºC",
                                f"Salida mezclada: {valor_2} ºC",
                            ]

                            observaciones_finales = (
                                observaciones_finales + "\nChecklist válvula termostática: " + " | ".join(checklist)
                            ).strip()

                        estado, resultado = registrar_control(
                            fecha_registro.strftime("%Y-%m-%d"),
                            punto,
                            tarea,
                            tipo_control,
                            valor,
                            valor_2,
                            valor_3,
                            unidad,
                            operario,
                            observaciones_finales,
                            ruta_foto,
                            valor_4=valor_4,
                        )

                        if estado == "OK":
                            st.success(f"✅ Control guardado correctamente: {resultado}")

                        elif estado == "SEGUIMIENTO":
                            st.warning(f"🟡 AFS EN SEGUIMIENTO: {resultado}")
                            st.info(
                                "Los valores reales de temperatura y cloro quedan registrados. "
                                "Este control de seguimiento no genera incidencia ni correctivo automático."
                            )
                            st.toast("🟡 AFS Entrada general P9 en seguimiento", icon="🟡")

                        elif estado == "RIESGO":
                            st.error(f"🚨 RIESGO LEGIONELLA: {resultado}")
                            st.warning("⚠️ Se ha registrado en incidencias y se ha generado una OT automática.")
                            st.toast("🚨 Riesgo Legionella detectado", icon="🚨")

                        elif estado == "ERROR":
                            st.error(resultado)

                        else:
                            st.warning(f"⚠️ INCIDENCIA LEGIONELLA: {resultado}")
                            st.warning("Se ha registrado en incidencias y se ha generado una OT automática.")
                            st.toast("⚠️ Incidencia Legionella registrada", icon="⚠️")
                
    with tab2:
        st.markdown("### 🗓️ Planificación Legionella")

        st.info(
            "Desde aquí puedes preparar los controles para septiembre, cambiar frecuencias "
            "y generar órdenes automáticamente cuando toque."
        )

        fecha_inicio_plan = st.date_input(
            "Fecha inicial de planificación",
            value=date(2026, 9, 1),
            key="legionella_fecha_inicio_plan"
        )

        col_plan1, col_plan2 = st.columns(2)

        with col_plan1:
            if st.button("🧱 Crear planificación automática desde puntos", use_container_width=True):
                creadas = sembrar_planificacion_legionella(fecha_inicio_plan.strftime("%Y-%m-%d"))

                if creadas > 0:
                    st.success(f"Se han creado {creadas} controles planificados.")
                else:
                    st.info("No se han creado controles nuevos. Ya existían o faltan puntos.")

                st.rerun()

        with col_plan2:
            if st.button("⚙️ Generar OT que tocan hoy", use_container_width=True):
                creadas, mensaje = generar_ots_legionella_planificadas()

                if creadas > 0:
                    st.success(mensaje)
                else:
                    st.info(mensaje)

                st.rerun()

        df_plan = obtener_planificacion_legionella()

        if df_plan.empty:
            st.warning("Todavía no hay planificación de Legionella.")
        else:
            df_plan["proxima_fecha_dt"] = pd.to_datetime(df_plan["proxima_fecha"], errors="coerce")
            df_plan["estado_control"] = df_plan["proxima_fecha_dt"].apply(
                lambda x: calcular_estado_control(x) if pd.notna(x) else "Sin fecha"
            )

            centro_f = st.selectbox(
                "Filtrar centro planificación",
                ["Todos"] + sorted(df_plan["centro"].dropna().unique().tolist()),
                key="filtro_plan_centro_leg"
            )

            df_filtrado = df_plan.copy()

            if centro_f != "Todos":
                df_filtrado = df_filtrado[df_filtrado["centro"] == centro_f]
            total = len(df_filtrado)
            toca = len(df_filtrado[df_filtrado["estado_control"] == "🔴 TOCA"])
            proximo = len(df_filtrado[df_filtrado["estado_control"] == "🟠 PRÓXIMO"])
            ok = len(df_filtrado[df_filtrado["estado_control"] == "🟢 OK"])
            
            c1, c2, c3, c4 = st.columns(4)
            c1.metric("Planificados", total)
            c2.metric("🔴 Toca", toca)
            c3.metric("🟠 Próximo", proximo)
            c4.metric("🟢 OK", ok)

            st.markdown("### Controles planificados")

            for _, row in df_filtrado.iterrows():
                estado = "Activo" if int(row["activo"] or 0) == 1 else "Inactivo"
                tipo_plan = str(row.get("tipo_planificacion") or "Automática")

                tipo_plan_normalizado = tipo_plan.strip().lower()

                if tipo_plan_normalizado == "especial":
                    icono_plan = "⭐ Especial"
                elif tipo_plan_normalizado == "especial única":
                    icono_plan = "⭐ Extraordinaria"
                else:
                    icono_plan = "🤖 Automática"

                sin_proxima_fecha = (
                    pd.isna(row.get("proxima_fecha"))
                    or str(row.get("proxima_fecha") or "").strip().lower()
                    in ["", "nan", "nat", "none"]
                )

                es_extraordinaria_finalizada = (
                    tipo_plan_normalizado == "especial única"
                    and int(row.get("activo") or 0) == 0
                    and sin_proxima_fecha
                )

                if es_extraordinaria_finalizada:
                    titulo = (
                        f"✅ FINALIZADA · {icono_plan} · "
                        f"{row['centro']} · {row['edificio']} · "
                        f"{row['punto']} · {row['tarea']} · {estado}"
                    )
                else:
                    proxima_txt = (
                        ""
                        if sin_proxima_fecha
                        else str(row.get("proxima_fecha") or "").strip()
                    )

                    titulo = (
                        f"{row['estado_control']} · {icono_plan} · "
                        f"{row['centro']} · {row['edificio']} · "
                        f"{row['punto']} · {row['tarea']} · "
                        f"{proxima_txt or 'Sin fecha'} · {estado}"
                    )

                with st.expander(titulo, expanded=False):
                    c1, c2 = st.columns(2)

                    with c1:
                        frecuencia = st.number_input(
                            "Frecuencia en días",
                            min_value=1,
                            max_value=365,
                            value=int(row["frecuencia_dias"] or 30),
                            step=1,
                            key=f"freq_leg_{row['id']}"
                        )

                        fecha_base = date.today()

                        tiene_proxima_fecha = not (
                            pd.isna(row.get("proxima_fecha"))
                            or str(row.get("proxima_fecha") or "").strip().lower()
                            in ["", "nan", "nat", "none"]
                        )

                        if tiene_proxima_fecha:
                            try:
                                fecha_convertida = pd.to_datetime(
                                    row["proxima_fecha"],
                                    errors="coerce"
                                )

                                if pd.notna(fecha_convertida):
                                    fecha_base = fecha_convertida.date()

                            except Exception:
                                fecha_base = date.today()

                        if es_extraordinaria_finalizada:
                            st.success(
                                "✅ Actuación extraordinaria finalizada · "
                                "sin próxima fecha"
                            )
                            proxima_fecha = None
                        else:
                            proxima_fecha = st.date_input(
                                "Próxima fecha",
                                value=fecha_base,
                                key=f"prox_leg_{row['id']}"
                            )

                    with c2:
                        operario = st.selectbox(
                            "Operario",
                            OPERARIOS,
                            index=OPERARIOS.index(row["operario"]) if row["operario"] in OPERARIOS else 0,
                            key=f"operario_plan_leg_{row['id']}"
                        )

                        if operario == "Otro":
                            operario = st.text_input(
                                "Nombre operario",
                                value=str(row["operario"] or ""),
                                key=f"operario_otro_plan_leg_{row['id']}"
                            )

                        generar_ot = st.checkbox(
                            "Generar OT cuando toque",
                            value=bool(row["generar_ot"]),
                            key=f"generar_ot_leg_{row['id']}"
                        )

                        activo = st.checkbox(
                            "Activo",
                            value=bool(row["activo"]),
                            key=f"activo_leg_{row['id']}"
                        )
                        unidad_consigna = "ºC"

                        if "cloro" in str(row["tarea"]).lower():
                            unidad_consigna = "mg/L"
                        
                        consigna_minima = st.number_input(
                            f"Consigna mínima {unidad_consigna}",
                            min_value=0.0,
                            max_value=100.0,
                            value=float(row["consigna_minima"] or 0),
                            step=0.1,
                            key=f"consigna_leg_{row['id']}"
                        )
                        
                        controla_consigna = st.checkbox(
                            "Controlar consigna",
                            value=bool(row["controla_consigna"]),
                            key=f"controla_consigna_leg_{row['id']}"
                        )

                    if st.button("💾 Guardar cambios", key=f"guardar_plan_leg_{row['id']}", use_container_width=True):
                        proxima_fecha_guardar = (
                            proxima_fecha.strftime("%Y-%m-%d")
                            if proxima_fecha is not None
                            else None
                        )

                        actualizar_plan_legionella(
                            row["id"],
                            frecuencia,
                            proxima_fecha_guardar,
                            operario,
                            generar_ot,
                            activo,
                            consigna_minima,
                            controla_consigna
                        )

                        st.success("Planificación actualizada.")
                        st.rerun()

                    st.markdown("---")

                    if st.button(
                        "🗑️ Borrar planificación",
                        key=f"borrar_plan_leg_{row['id']}",
                        use_container_width=True
                    ):
                        borrar_plan_legionella(row["id"])

                        st.warning(
                            f"Planificación eliminada: "
                            f"{row['punto']} - {row['tarea']}"
                        )

                        st.rerun()

            st.markdown("### Vista rápida")

            df_mostrar = df_filtrado.copy()
            st.dataframe(
                df_mostrar[
                    [
                        "estado_control",
                        "centro",
                        "edificio",
                        "planta",
                        "punto",
                        "tarea",
                        "frecuencia_dias",
                        "proxima_fecha",
                        "operario",
                        "activo",
                        "generar_ot",
                    ]
                ],
                use_container_width=True,
                hide_index=True
            )

    with tab3:
        st.markdown("### ⚙️ Gestión de puntos Legionella")

        st.info(
            "Desde aquí puedes crear, editar, activar/desactivar puntos, crear tareas manuales "
            "y limpiar duplicados."
        )

        with st.expander("➕ Crear nuevo punto", expanded=True):
            col1, col2 = st.columns(2)

            with col1:
                centro_nuevo = st.selectbox(
                    "Centro",
                    list(CENTROS.keys()),
                    key="nuevo_punto_centro"
                )

                edificios_disponibles = list(CENTROS.get(centro_nuevo, {}).keys())

                edificio_nuevo = st.selectbox(
                    "Edificio / zona",
                    edificios_disponibles + ["Otro"],
                    key="nuevo_punto_edificio"
                )

                if edificio_nuevo == "Otro":
                    edificio_nuevo = st.text_input(
                        "Nombre edificio / zona",
                        key="nuevo_punto_edificio_otro"
                    )

                plantas_nuevo = obtener_plantas_legionella(
                    centro_nuevo,
                    edificio_nuevo,
                )

                if plantas_nuevo:
                    planta_nueva = st.selectbox(
                        "Planta",
                        plantas_nuevo,
                        key="nuevo_punto_planta",
                    )
                else:
                    planta_nueva = st.text_input(
                        "Planta",
                        placeholder=(
                            "Ejemplo: Planta 0, Planta 2, Terrado..."
                        ),
                        key="nuevo_punto_planta_manual",
                        help=(
                            "No se ha encontrado este edificio en el "
                            "catálogo central. Indica la planta real."
                        ),
                    )

                instalacion_nueva = st.selectbox(
                    "Instalación",
                    ["ACS", "AFCH", "Solar", "Otro"],
                    key="nuevo_punto_instalacion"
                )

                if instalacion_nueva == "Otro":
                    instalacion_nueva = st.text_input(
                        "Nombre instalación",
                        key="nuevo_punto_instalacion_otro"
                    )

            with col2:
                tipo_punto_nuevo = st.selectbox(
                    "Tipo de punto",
                    [
                        "acumulador",
                        "acumulador_solar",
                        "retorno",
                        "grifo",
                        "ducha",
                        "deposito",
                        "muestra",
                        "fuente",
                        "lavamanos",
                        "Válvulas",
                        "otro",
                    ],
                    key="nuevo_punto_tipo"
                )

                tipo_control_punto_nuevo = st.selectbox(
                    "Tipo de control",
                    [
                        "Solo AFS",
                        "Seguimiento AFS (sin correctiva)",
                        "Solo ACS",
                        "ACS terminal mezclada",
                        "ACS + AFS",
                        "Acumulador",
                        "Retorno",
                        "Muestra",
                        "Depósitos solares",
                        "Choque térmico",
                        "Solo temperatura",
                        "Sala ACS completa",
                        "Válvula termostática",
                        "Circuito mezclado duchas",
                    ],
                    key="nuevo_punto_tipo_control"
                )

                nombre_punto_nuevo = st.text_input(
                    "Nombre del punto",
                    placeholder="Ejemplo: Acumulador ACS Principal",
                    key="nuevo_punto_nombre"
                )

                ubicacion_nueva = st.text_input(
                    "Ubicación",
                    placeholder="Ejemplo: Cuarto calderas",
                    key="nuevo_punto_ubicacion"
                )

                numero_terminales_nuevo = st.number_input(
                    "Número de terminales",
                    min_value=1,
                    value=1,
                    step=1,
                    key="nuevo_punto_terminales"
                )

            observaciones_nueva = st.text_area(
                "Observaciones",
                key="nuevo_punto_observaciones"
            )

            if st.button("💾 Crear punto Legionella", use_container_width=True):
                if not centro_nuevo or not edificio_nuevo or not instalacion_nueva or not tipo_punto_nuevo or not nombre_punto_nuevo:
                    st.error("Faltan datos obligatorios.")
                else:
                    crear_punto_legionella(
                        centro_nuevo,
                        edificio_nuevo,
                        instalacion_nueva,
                        tipo_punto_nuevo,
                        tipo_control_punto_nuevo,
                        nombre_punto_nuevo,
                        ubicacion_nueva,
                        numero_terminales_nuevo,
                        observaciones_nueva,
                        planta_nueva,
                    )

                    st.success("Punto creado correctamente.")
                    st.rerun()

        with st.expander("➕ Añadir tarea especial", expanded=False):
            puntos_tarea = obtener_puntos_legionella_admin()

            if puntos_tarea.empty:
                st.info("Primero debes crear algún punto.")
            else:
                centro_tarea = st.selectbox(
                    "Centro",
                    sorted(puntos_tarea["centro"].dropna().astype(str).unique().tolist()),
                    key="tarea_manual_centro"
                )

                df_centro = puntos_tarea[puntos_tarea["centro"] == centro_tarea]

                edificio_tarea = st.selectbox(
                    "Edificio / zona",
                    sorted(df_centro["edificio"].dropna().astype(str).unique().tolist()),
                    key="tarea_manual_edificio"
                )

                df_edificio = df_centro[df_centro["edificio"] == edificio_tarea]

                punto_tarea = st.selectbox(
                    "Punto",
                    sorted(df_edificio["nombre_punto"].dropna().astype(str).unique().tolist()),
                    key="tarea_manual_punto"
                )

                fila_punto = df_edificio[df_edificio["nombre_punto"] == punto_tarea].iloc[0]

                tarea_manual = st.selectbox(
                    "Control / tarea",
                    [
                        "Control sala ACS",
                        "Control punto terminal completo",
                        "Control AFS",
                        "Control ACS terminal",
                        "Temperatura acumulador",
                        "Temperatura impulsión ACS",
                        "Temperatura retorno",
                        "Control válvula termostática",
                        "Control circuito duchas mezclado",
                        "Choque térmico",
                        "Purga",
                        "Revisión trimestral acumulador ACS",
                        "Revisión visual",
                        "Limpieza y desinfección acumulador",
                        "Limpieza y desinfección depósito AFCH",
                        "Puesta en servicio acumulador ACS",
                    ],
                    key="tarea_manual_nombre"
                )

                es_puesta_servicio_manual = (
                    tarea_manual == "Puesta en servicio acumulador ACS"
                )

                fecha_programada_manual = st.date_input(
                    "Fecha prevista",
                    value=date.today(),
                    key="tarea_manual_fecha_programada",
                    help=(
                        "Fecha en la que quieres que esta actuación "
                        "genere la OT. La fecha real del registro "
                        "seguirá siendo editable al ejecutarla."
                    ),
                )

                if es_puesta_servicio_manual:
                    st.info(
                        "Esta tarea será extraordinaria y se desactivará "
                        "automáticamente después de guardarla una vez."
                    )

                frecuencia_manual = st.number_input(
                    "Frecuencia en días",
                    min_value=1,
                    max_value=730,
                    value=(
                        1
                        if es_puesta_servicio_manual
                        else (
                            90
                            if tarea_manual == "Revisión trimestral acumulador ACS"
                            else 30
                        )
                    ),
                    step=1,
                    key="tarea_manual_frecuencia",
                    disabled=es_puesta_servicio_manual,
                    help=(
                        "En puesta en servicio no se repite: "
                        "es una sola ejecución."
                        if es_puesta_servicio_manual
                        else None
                    ),
                )

                unidad_manual = unidad_por_tarea(tarea_manual)

                if not unidad_manual:
                    unidad_manual = st.selectbox(
                        "Unidad",
                        ["Realizado/No realizado", "OK/KO", "ºC", "mg/L", "Otra"],
                        key="tarea_manual_unidad"
                    )
                else:
                    st.info(f"Unidad: {unidad_manual}")

                operario_manual = st.selectbox(
                    "Operario",
                    OPERARIOS,
                    index=OPERARIOS.index(operario_por_centro(centro_tarea))
                    if operario_por_centro(centro_tarea) in OPERARIOS else 0,
                    key="tarea_manual_operario"
                )

                if operario_manual == "Otro":
                    operario_manual = st.text_input(
                        "Nombre operario",
                        key="tarea_manual_operario_otro"
                    )

                generar_ot_manual = st.checkbox(
                    "Generar OT cuando toque",
                    value=True,
                    key="tarea_manual_generar_ot"
                )

                if st.button("💾 Crear tarea sobre este punto", use_container_width=True):
                    crear_tarea_legionella_manual(
                        fila_punto["id"],
                        centro_tarea,
                        edificio_tarea,
                        fila_punto["instalacion"],
                        punto_tarea,
                        tarea_manual,
                        frecuencia_manual,
                        unidad_manual,
                        operario_manual,
                        generar_ot_manual,
                        fecha_programada_manual.strftime("%Y-%m-%d"),
                        str(fila_punto.get("planta") or "").strip(),
                    )

                    st.success("Tarea creada correctamente sobre el punto seleccionado.")
                    st.rerun()

        st.markdown("---")
        st.markdown("### Puntos existentes")

        try:
            puntos_admin = obtener_puntos_legionella_admin()
        except Exception as e:
            st.error(f"No se han podido cargar los puntos: {e}")
            puntos_admin = pd.DataFrame()

        if puntos_admin.empty:
            st.info("No hay puntos registrados. Crea el primer punto arriba.")
        else:
            centro_filtro_puntos = st.selectbox(
                "Filtrar centro",
                ["Todos"] + sorted(
                    puntos_admin["centro"].dropna().astype(str).unique().tolist()
                ),
                key="filtro_admin_puntos_leg",
            )

            buscar_punto_leg = st.text_input(
                "Buscar punto",
                placeholder="Ejemplo: acumulador, AFS-04, ducha, retorno...",
                key="buscar_admin_puntos_leg",
            ).strip().lower()

            df_puntos_admin = puntos_admin.copy()

            if centro_filtro_puntos != "Todos":
                df_puntos_admin = df_puntos_admin[
                    df_puntos_admin["centro"] == centro_filtro_puntos
                ]

            if buscar_punto_leg:
                cols_busqueda = [
                    c for c in [
                        "centro", "edificio", "planta", "instalacion",
                        "nombre_punto", "ubicacion"
                    ] if c in df_puntos_admin.columns
                ]
                texto_busqueda = (
                    df_puntos_admin[cols_busqueda]
                    .fillna("")
                    .astype(str)
                    .agg(" ".join, axis=1)
                    .str.lower()
                )
                df_puntos_admin = df_puntos_admin[
                    texto_busqueda.str.contains(buscar_punto_leg, regex=False)
                ]

            st.caption(f"Puntos encontrados: {len(df_puntos_admin)}")

            if df_puntos_admin.empty:
                st.info("No hay puntos que coincidan con los filtros.")
            else:
                opciones_ids = df_puntos_admin["id"].astype(int).tolist()
                filas_por_id = {
                    int(fila["id"]): fila
                    for _, fila in df_puntos_admin.iterrows()
                }

                def _etiqueta_punto_legionella(id_punto):
                    fila = filas_por_id[int(id_punto)]
                    icono = "🟢" if int(fila.get("activo") or 0) == 1 else "⚪"
                    planta_txt = str(fila.get("planta") or "⚠️ Sin planta").strip()
                    return (
                        f"{icono} {fila.get('centro', '')} · "
                        f"{fila.get('edificio', '')} · {planta_txt} · "
                        f"{fila.get('instalacion', '')} · "
                        f"{fila.get('nombre_punto', '')}"
                    )

                id_punto_sel = st.selectbox(
                    "Punto a abrir",
                    opciones_ids,
                    format_func=_etiqueta_punto_legionella,
                    key="legionella_punto_admin_abierto",
                )

                row = filas_por_id[int(id_punto_sel)]
                estado_txt = "Activo" if int(row.get("activo") or 0) == 1 else "Inactivo"

                st.markdown(f"#### {estado_txt} · {row.get('nombre_punto', '')}")
                st.caption(
                    f"📍 {row.get('centro', '')} · {row.get('edificio', '')} · "
                    f"{row.get('planta') or '⚠️ Sin planta'}"
                )

                if row.get("plano_data") is not None and row.get("plano_data") != b"":
                    st.download_button(
                        "🗺️ Ver / descargar plano actual",
                        data=bytes(row["plano_data"]),
                        file_name=row.get("plano_nombre") or f"plano_punto_{row['id']}.pdf",
                        mime="application/pdf",
                        key=f"descargar_plano_punto_{row['id']}",
                        use_container_width=True,
                    )

                with st.form(key=f"form_editar_punto_leg_{row['id']}"):
                    col1, col2 = st.columns(2)

                    with col1:
                        centros_leg = list(CENTROS.keys())
                        centro_actual = str(row.get("centro") or "")
                        centro_edit = st.selectbox(
                            "Centro",
                            centros_leg,
                            index=centros_leg.index(centro_actual) if centro_actual in centros_leg else 0,
                        )

                        edificios_edit = list(CENTROS.get(centro_edit, {}).keys())
                        opciones_edificio_edit = edificios_edit + ["Otro"]
                        edificio_actual = str(row.get("edificio") or "")
                        edificio_base = edificio_actual if edificio_actual in opciones_edificio_edit else "Otro"
                        edificio_edit = st.selectbox(
                            "Edificio / zona",
                            opciones_edificio_edit,
                            index=opciones_edificio_edit.index(edificio_base),
                        )

                        if edificio_edit == "Otro":
                            edificio_edit = st.text_input(
                                "Nombre edificio / zona",
                                value=edificio_actual,
                            )

                        plantas_edit = obtener_plantas_legionella(centro_edit, edificio_edit)
                        planta_actual = str(row.get("planta") or "").strip()

                        if plantas_edit:
                            opciones_planta_edit = ["⚠️ Seleccionar planta"] + list(plantas_edit)
                            if planta_actual and planta_actual not in opciones_planta_edit:
                                opciones_planta_edit.append(planta_actual)

                            valor_planta = (
                                planta_actual
                                if planta_actual in opciones_planta_edit
                                else "⚠️ Seleccionar planta"
                            )

                            planta_edit = st.selectbox(
                                "Planta",
                                opciones_planta_edit,
                                index=opciones_planta_edit.index(valor_planta),
                            )
                            planta_edit_guardar = "" if planta_edit == "⚠️ Seleccionar planta" else planta_edit
                        else:
                            planta_edit_guardar = st.text_input(
                                "Planta",
                                value=planta_actual,
                                placeholder="Ejemplo: Planta 1, Planta 2...",
                            )

                        instalacion_edit = st.text_input(
                            "Instalación",
                            value=str(row.get("instalacion") or ""),
                        )

                        opciones_tipo_punto = [
                            "acumulador", "acumulador_solar", "retorno", "grifo",
                            "ducha", "deposito", "muestra", "fuente", "lavamanos",
                            "Válvulas", "otro",
                        ]
                        valor_tipo_punto = row.get("tipo_punto") or ""
                        tipo_edit = st.selectbox(
                            "Tipo de punto",
                            opciones_tipo_punto,
                            index=opciones_tipo_punto.index(valor_tipo_punto)
                            if valor_tipo_punto in opciones_tipo_punto else 0,
                        )

                        opciones_tipo_control = [
                            "Solo AFS", "Seguimiento AFS (sin correctiva)",
                            "Solo ACS", "ACS terminal mezclada", "ACS + AFS",
                            "Acumulador", "Retorno", "Muestra", "Depósitos solares",
                            "Sala ACS completa", "Válvula termostática", "Solo temperatura",
                            "Choque térmico", "Circuito mezclado duchas",
                        ]
                        valor_tipo_control = row.get("tipo_control_punto") or ""
                        tipo_control_punto_edit = st.selectbox(
                            "Tipo de control",
                            opciones_tipo_control,
                            index=opciones_tipo_control.index(valor_tipo_control)
                            if valor_tipo_control in opciones_tipo_control else 0,
                        )

                        st.markdown("#### 🧭 Clasificación panel")
                        opciones_categoria_panel = ["", "ACS", "AFS", "SOLAR", "RETORNO", "VTM", "DUCHA", "MUESTRA", "OTRO"]
                        valor_categoria_panel = row.get("categoria_panel") or ""
                        categoria_panel_edit = st.selectbox(
                            "Categoría panel",
                            opciones_categoria_panel,
                            index=opciones_categoria_panel.index(valor_categoria_panel)
                            if valor_categoria_panel in opciones_categoria_panel else 0,
                        )

                        opciones_subcategoria_panel = ["", "ACUMULADOR", "DEPOSITO", "TERMINAL", "RETORNO", "VALVULA", "PUNTO_MUESTRA", "BAJO_USO", "OTRO"]
                        valor_subcategoria_panel = row.get("subcategoria_panel") or ""
                        subcategoria_panel_edit = st.selectbox(
                            "Subcategoría panel",
                            opciones_subcategoria_panel,
                            index=opciones_subcategoria_panel.index(valor_subcategoria_panel)
                            if valor_subcategoria_panel in opciones_subcategoria_panel else 0,
                        )

                        codigo_panel_edit = st.text_input(
                            "Código panel",
                            value=str(row.get("codigo_panel") or ""),
                            placeholder="Ej: ACS-01, AFS-01, PT-01, VTM-01",
                        )

                    with col2:
                        nombre_edit = st.text_input(
                            "Nombre punto",
                            value=str(row.get("nombre_punto") or ""),
                        )
                        ubicacion_edit = st.text_input(
                            "Ubicación",
                            value=str(row.get("ubicacion") or ""),
                        )
                        numero_terminales_edit = st.number_input(
                            "Número de terminales",
                            min_value=1,
                            value=int(row.get("numero_terminales", 1) or 1),
                            step=1,
                        )
                        plano_pdf = st.file_uploader(
                            "🗺️ Sustituir / añadir plano",
                            type=["pdf"],
                        )
                        observaciones_edit = st.text_area(
                            "Observaciones",
                            value=str(row.get("observaciones") or ""),
                        )
                        activo_edit = st.checkbox(
                            "Punto activo",
                            value=bool(row.get("activo")),
                        )

                    guardar_punto = st.form_submit_button(
                        "💾 Guardar cambios del punto",
                        use_container_width=True,
                        type="primary",
                    )

                if guardar_punto:
                    if not str(planta_edit_guardar or "").strip():
                        st.error("Selecciona la planta real antes de guardar.")
                    else:
                        plano_nombre = None
                        plano_data = None
                        if plano_pdf is not None:
                            plano_nombre = plano_pdf.name
                            plano_data = plano_pdf.getvalue()

                        actualizar_punto_legionella(
                            row["id"],
                            centro_edit,
                            edificio_edit,
                            instalacion_edit,
                            tipo_edit,
                            tipo_control_punto_edit,
                            nombre_edit,
                            ubicacion_edit,
                            numero_terminales_edit,
                            str(row.get("ubicacion_exacta", "") or ""),
                            observaciones_edit,
                            activo_edit,
                            plano_nombre,
                            plano_data,
                            categoria_panel_edit,
                            subcategoria_panel_edit,
                            codigo_panel_edit,
                            planta_edit_guardar,
                        )
                        st.success("Punto actualizado correctamente.")
                        st.rerun()

                with st.expander("🗑️ Borrar este punto", expanded=False):
                    confirmar_borrar_punto = st.checkbox(
                        "Confirmo borrar definitivamente este punto",
                        key=f"confirmar_borrar_punto_{row['id']}",
                    )
                    if st.button(
                        "🗑️ Borrar punto Legionella",
                        key=f"borrar_punto_legionella_{row['id']}",
                        use_container_width=True,
                    ):
                        if not confirmar_borrar_punto:
                            st.error("Marca primero la casilla de confirmación.")
                        else:
                            if borrar_punto_legionella(row["id"]):
                                st.cache_data.clear()
                                st.success("Punto Legionella borrado correctamente.")
                                st.rerun()
                            else:
                                st.error("No se ha podido borrar el punto Legionella.")

                with st.expander("📋 Vista rápida de puntos", expanded=False):
                    columnas_vista = [
                        c for c in [
                            "centro", "edificio", "planta", "instalacion",
                            "nombre_punto", "tipo_punto", "tipo_control_punto", "activo"
                        ] if c in df_puntos_admin.columns
                    ]
                    st.dataframe(
                        df_puntos_admin[columnas_vista],
                        use_container_width=True,
                        hide_index=True,
                    )

    with tab4:
        st.markdown("### 📁 Informes externos Legionella")

        st.info(
            "Aquí puedes guardar informes de empresas externas: "
            "analíticas, limpiezas de depósitos, desinfecciones, "
            "certificados y revisiones."
        )

        if os.getenv("DATABASE_URL"):
            ejecutar("""
                CREATE TABLE IF NOT EXISTS legionella_informes (
                    id SERIAL PRIMARY KEY,
                    tipo_informe TEXT,
                    empresa TEXT,
                    centro TEXT,
                    edificio TEXT,
                    instalacion TEXT,
                    punto TEXT,
                    fecha_actuacion TEXT,
                    fecha_informe TEXT,
                    resultado TEXT,
                    numero_informe TEXT,
                    pdf TEXT,
                    pdf_nombre TEXT,
                    pdf_data BYTEA,
                    proxima_fecha TEXT,
                    observaciones TEXT
                )
            """)
        else:
            ejecutar("""
                CREATE TABLE IF NOT EXISTS legionella_informes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tipo_informe TEXT,
                    empresa TEXT,
                    centro TEXT,
                    edificio TEXT,
                    instalacion TEXT,
                    punto TEXT,
                    fecha_actuacion TEXT,
                    fecha_informe TEXT,
                    resultado TEXT,
                    numero_informe TEXT,
                    pdf TEXT,
                    pdf_nombre TEXT,
                    pdf_data BLOB,
                    proxima_fecha TEXT,
                    observaciones TEXT
                )
            """)

        try:
            ejecutar("ALTER TABLE legionella_informes ADD COLUMN pdf_nombre TEXT")
        except Exception:
            pass

        try:
            if os.getenv("DATABASE_URL"):
                ejecutar("ALTER TABLE legionella_informes ADD COLUMN pdf_data BYTEA")
            else:
                ejecutar("ALTER TABLE legionella_informes ADD COLUMN pdf_data BLOB")
        except Exception:
            pass

        # Vinculación manual de informes sustituidos; no modifica fechas ni PDFs.
        try:
            ejecutar("ALTER TABLE legionella_informes ADD COLUMN renovado_por INTEGER")
        except Exception:
            pass

        with st.expander("➕ Subir informe externo", expanded=True):

            col1, col2 = st.columns(2)

            with col1:
                tipo_informe = st.selectbox(
                    "Tipo informe",
                    [
                        "Analítica laboratorio",
                        "Limpieza y desinfección acumulador ACS",
                        "Limpieza y desinfección depósito AFCH",
                        "Limpieza y desinfección red AFCH",
                        "Desinfección",
                        "Revisión externa",
                        "Certificado",
                        "Otro"
                    ],
                    key="leg_tipo_informe"
                )

                empresa = st.text_input("Empresa externa", key="leg_empresa")

                centro = st.selectbox(
                    "Centro",
                    list(CENTROS.keys()),
                    key="leg_centro"
                )

                edificio = st.text_input("Edificio / zona", key="leg_edificio")

                instalacion = st.selectbox(
                    "Instalación",
                    ["ACS", "AFCH", "Solar", "Otro"],
                    key="leg_instalacion"
                )

            with col2:
                punto = st.text_input("Punto / depósito", key="leg_punto")

                fecha_actuacion = st.date_input(
                    "Fecha actuación",
                    value=date.today(),
                    key="leg_fecha_actuacion"
                )

                fecha_informe = st.date_input(
                    "Fecha informe",
                    value=date.today(),
                    key="leg_fecha_informe"
                )

                resultado = st.selectbox(
                    "Resultado",
                    ["Correcto", "Con incidencias", "Pendiente"],
                    key="leg_resultado"
                )

                numero_informe = st.text_input(
                    "Número informe",
                    key="leg_numero_informe"
                )

            frecuencia = st.selectbox(
                "Próxima actuación",
                [
                    "Sin recordatorio",
                    "90 días",
                    "180 días",
                    "365 días"
                ],
                key="leg_frecuencia"
            )

            dias = 0

            if frecuencia == "90 días":
                dias = 90
            elif frecuencia == "180 días":
                dias = 180
            elif frecuencia == "365 días":
                dias = 365

            proxima_fecha = ""

            if dias > 0:
                proxima_fecha = (
                    fecha_actuacion + timedelta(days=dias)
                ).strftime("%Y-%m-%d")

            pdf_files = st.file_uploader(
                "Subir PDF informe(s)",
                type=["pdf"],
                accept_multiple_files=True,
                key="leg_pdf"
            )

            observaciones = st.text_area(
                "Observaciones",
                key="leg_observaciones"
            )

            if st.button(
                "💾 Guardar informe",
                use_container_width=True,
                key="guardar_informe_legionella"
            ):

                ruta_pdf = ""
                pdf_nombre = ""
                pdf_data = None

                if pdf_files:
                    nombres_pdf = []
                    datos_pdf = []

                    for pdf_file in pdf_files:
                        nombre_limpio = (
                            pdf_file.name
                            .replace(" ", "_")
                            .replace("/", "_")
                            .replace("\\", "_")
                            .replace(":", "_")
                        )

                        nombres_pdf.append(nombre_limpio)
                        datos_pdf.append(pdf_file.getvalue())

                    pdf_nombre = "|".join(nombres_pdf)
                    pdf_data = b"|||PDF_SEPARADOR|||".join(datos_pdf)

                ejecutar("""
                    INSERT INTO legionella_informes
                    (
                        tipo_informe,
                        empresa,
                        centro,
                        edificio,
                        instalacion,
                        punto,
                        fecha_actuacion,
                        fecha_informe,
                        resultado,
                        numero_informe,
                        pdf,
                        pdf_nombre,
                        pdf_data,
                        proxima_fecha,
                        observaciones
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    tipo_informe,
                    empresa,
                    centro,
                    edificio,
                    instalacion,
                    punto,
                    fecha_actuacion.strftime("%Y-%m-%d"),
                    fecha_informe.strftime("%Y-%m-%d"),
                    resultado,
                    numero_informe,
                    ruta_pdf,
                    pdf_nombre,
                    pdf_data,
                    proxima_fecha,
                    observaciones
                ))

                st.success("Informe guardado correctamente.")
                st.rerun()

        st.markdown("### 📚 Histórico informes externos")

        df_inf = leer_df("""
            SELECT
                id,
                tipo_informe,
                empresa,
                centro,
                edificio,
                instalacion,
                punto,
                fecha_actuacion,
                fecha_informe,
                resultado,
                numero_informe,
                pdf,
                pdf_nombre,
                proxima_fecha,
                observaciones,
                renovado_por
            FROM legionella_informes
            ORDER BY fecha_informe DESC, id DESC
        """)

        if df_inf.empty:
            st.info("Todavía no hay informes guardados.")

        else:
            if "proxima_fecha" in df_inf.columns:
                df_inf["estado"] = df_inf["proxima_fecha"].apply(
                    lambda x:
                        "🔴 TOCA"
                        if str(x) != "" and pd.notna(x) and pd.to_datetime(x) <= pd.Timestamp.today()
                        else (
                            "🟠 PRÓXIMO"
                            if str(x) != "" and pd.notna(x) and pd.to_datetime(x) <= (pd.Timestamp.today() + pd.Timedelta(days=30))
                            else "🟢 OK"
                        )
                )
            else:
                df_inf["estado"] = "🟢 OK"

            # Solo se oculta el vencimiento si el informe sustituto sigue existiendo.
            informes_por_id = {int(r["id"]): r for _, r in df_inf.iterrows()}
            for idx, informe in df_inf.iterrows():
                enlace = informe.get("renovado_por")
                if pd.notna(enlace) and int(enlace) in informes_por_id:
                    df_inf.at[idx, "estado"] = "⚪ RENOVADO"

            st.dataframe(
                df_inf[
                    [
                        "estado",
                        "tipo_informe",
                        "empresa",
                        "centro",
                        "edificio",
                        "instalacion",
                        "punto",
                        "fecha_informe",
                        "resultado",
                        "proxima_fecha"
                    ]
                ],
                use_container_width=True,
                hide_index=True
            )

            st.markdown("### 📎 PDFs / acciones")

            for _, row in df_inf.iterrows():

                col_pdf, col_borrar = st.columns([4, 1])

                with col_pdf:
                    titulo_pdf = (
                        f"📄 {row['tipo_informe']} · "
                        f"{row['empresa']} · "
                        f"{row['fecha_informe']}"
                    )

                    conn_pdf = conectar()
                    cur_pdf = conn_pdf.cursor()

                    try:

                        cur_pdf.execute(
                            adaptar_sql("""
                                SELECT pdf_data
                                FROM legionella_informes
                                WHERE id = ?
                            """),
                            (int(row["id"]),)
                        )

                        fila_pdf = cur_pdf.fetchone()

                        pdf_data = (
                            fila_pdf[0]
                            if fila_pdf
                            else None
                        )

                    finally:

                        conn_pdf.close()

                    if pdf_data is not None and pdf_data != b"":

                        nombres = str(row.get("pdf_nombre") or "").split("|")
                        archivos = bytes(pdf_data).split(b"|||PDF_SEPARADOR|||")
                    
                        st.markdown(f"**{titulo_pdf}**")
                    
                        for i, archivo_pdf in enumerate(archivos):
                            nombre_descarga = (
                                nombres[i]
                                if i < len(nombres) and nombres[i]
                                else f"informe_legionella_{row['id']}_{i + 1}.pdf"
                            )
                    
                            st.download_button(
                                label=f"📄 Descargar {nombre_descarga}",
                                data=archivo_pdf,
                                file_name=nombre_descarga,
                                mime="application/pdf",
                                key=f"pdf_leg_db_{row['id']}_{i}"
                            )

                    elif row.get("pdf") and Path(str(row["pdf"])).exists():
                        with open(row["pdf"], "rb") as f:
                            st.download_button(
                                label=titulo_pdf,
                                data=f.read(),
                                file_name=Path(row["pdf"]).name,
                                mime="application/pdf",
                                key=f"pdf_leg_old_{row['id']}"
                            )

                    else:
                        st.warning(f"{titulo_pdf} — PDF no disponible.")

                with col_pdf:
                    st.caption(f"{row['estado']} · {row['centro']} · {row['edificio']} · {row['instalacion']} · {row['punto']} · Informe {row['numero_informe']}")
                    id_actual = int(row["id"])
                    enlace = row.get("renovado_por")
                    if pd.notna(enlace):
                        sustituto = informes_por_id.get(int(enlace))
                        if sustituto is not None:
                            st.caption(f"Renovado por: {sustituto['numero_informe']} · {sustituto['fecha_actuacion']} · {sustituto['punto']}")
                        if st.button("Deshacer renovación", key=f"leg_desrenovar_{id_actual}"):
                            ejecutar("UPDATE legionella_informes SET renovado_por = NULL WHERE id = ?", (id_actual,))
                            st.rerun()
                    else:
                        fecha_anterior = pd.to_datetime(row["fecha_actuacion"], errors="coerce")
                        candidatos = {}
                        for id_nuevo, nuevo in informes_por_id.items():
                            fecha_nueva = pd.to_datetime(nuevo["fecha_actuacion"], errors="coerce")
                            if (id_nuevo != id_actual and pd.notna(fecha_anterior)
                                and pd.notna(fecha_nueva) and fecha_nueva > fecha_anterior
                                and all(str(nuevo[c]).strip().casefold() == str(row[c]).strip().casefold()
                                        for c in ("centro", "instalacion", "tipo_informe"))
                                and str(nuevo["resultado"]).strip() == "Correcto"
                                and pd.notna(pd.to_datetime(nuevo["proxima_fecha"], errors="coerce"))):
                                candidatos[id_nuevo] = nuevo
                        if candidatos:
                            with st.expander("Marcar como renovado", expanded=False):
                                elegido = st.selectbox(
                                    "Informe que sustituye al anterior",
                                    [None] + list(candidatos),
                                    format_func=lambda i: "Seleccionar informe" if i is None else
                                        f"{candidatos[i]['numero_informe']} · {candidatos[i]['fecha_actuacion']} · {candidatos[i]['edificio']} · {candidatos[i]['punto']} · ID {i}",
                                    key=f"leg_sustituto_{id_actual}",
                                )
                                confirma = st.checkbox("Confirmo que corresponde al mismo punto y control", key=f"leg_confirma_renov_{id_actual}")
                                if st.button("Guardar renovación", key=f"leg_renovar_{id_actual}", disabled=elegido is None or not confirma):
                                    ejecutar("UPDATE legionella_informes SET renovado_por = ? WHERE id = ? AND renovado_por IS NULL", (int(elegido), id_actual))
                                    st.rerun()

                with col_borrar:
                    if st.button(
                        "🗑️ Borrar",
                        key=f"borrar_informe_leg_{row['id']}"
                    ):
                        try:
                            referencias = leer_df("SELECT id FROM legionella_informes WHERE renovado_por = ?", (int(row["id"]),))
                            if not referencias.empty:
                                st.warning("Deshaz primero las renovaciones vinculadas a este informe.")
                                continue
                            ejecutar("""
                                DELETE FROM legionella_informes
                                WHERE id = ?
                            """, (int(row["id"]),))

                            st.success("Informe eliminado correctamente.")
                            st.rerun()

                        except Exception as e:
                            st.error(f"Error al borrar informe: {e}")


    with tab5:
        st.markdown("### Próximos controles / estado")

        df_plan = obtener_planificacion_legionella()

        if not df_plan.empty:
            df_plan["proxima_fecha_dt"] = pd.to_datetime(df_plan["proxima_fecha"], errors="coerce")
            df_plan["estado_control"] = df_plan["proxima_fecha_dt"].apply(
                lambda x: calcular_estado_control(x) if pd.notna(x) else "Sin fecha"
            )

            total = len(df_plan)
            toca = len(df_plan[df_plan["estado_control"] == "🔴 TOCA"])
            proximo = len(df_plan[df_plan["estado_control"] == "🟠 PRÓXIMO"])
            ok = len(df_plan[df_plan["estado_control"] == "🟢 OK"])

            c1, c2, c3, c4 = st.columns(4)
            c1.metric("Controles", total)
            c2.metric("🔴 Toca", toca)
            c3.metric("🟠 Próximo", proximo)
            c4.metric("🟢 OK", ok)

            st.dataframe(
                df_plan[
                    [
                        "estado_control",
                        "centro",
                        "edificio",
                        "planta",
                        "punto",
                        "tarea",
                        "frecuencia_dias",
                        "proxima_fecha",
                        "operario",
                    ]
                ],
                use_container_width=True,
                hide_index=True,
            )

        else:
            df = leer_df("""
                SELECT fecha, centro, edificio, planta, instalacion, punto, tarea, estado, resultado, operario
                FROM legionella_registros
                WHERE centro IS NOT NULL
                  AND edificio IS NOT NULL
                  AND punto IS NOT NULL
                  AND tarea IS NOT NULL
                ORDER BY fecha DESC, id DESC
            """)

            if df.empty:
                st.info("Todavía no hay controles registrados ni planificación creada.")
            else:
                df["fecha"] = pd.to_datetime(df["fecha"])

                df_ultimos = (
                    df.sort_values("fecha", ascending=False)
                    .drop_duplicates(subset=["centro", "edificio", "punto", "tarea"])
                    .copy()
                )

                df_ultimos["frecuencia_dias"] = df_ultimos["tarea"].apply(dias_frecuencia)
                df_ultimos["proxima_fecha"] = (
                    df_ultimos["fecha"] + pd.to_timedelta(df_ultimos["frecuencia_dias"], unit="D")
                )
                df_ultimos["estado_control"] = df_ultimos["proxima_fecha"].apply(calcular_estado_control)

                total = len(df_ultimos)
                toca = len(df_ultimos[df_ultimos["estado_control"] == "🔴 TOCA"])
                proximo = len(df_ultimos[df_ultimos["estado_control"] == "🟠 PRÓXIMO"])
                ok = len(df_ultimos[df_ultimos["estado_control"] == "🟢 OK"])

                c1, c2, c3, c4 = st.columns(4)
                c1.metric("Controles", total)
                c2.metric("🔴 Toca", toca)
                c3.metric("🟠 Próximo", proximo)
                c4.metric("🟢 OK", ok)

                st.markdown("### Detalle")

                df_ultimos["fecha"] = df_ultimos["fecha"].dt.strftime("%Y-%m-%d")
                df_ultimos["proxima_fecha"] = df_ultimos["proxima_fecha"].dt.strftime("%Y-%m-%d")

                st.dataframe(
                    df_ultimos[
                        [
                            "estado_control",
                            "centro",
                            "edificio",
                            "punto",
                            "tarea",
                            "fecha",
                            "proxima_fecha",
                            "resultado",
                            "operario",
                        ]
                    ],
                    use_container_width=True,
                    hide_index=True,
                )

    with tab6:
        st.markdown("### Histórico de controles")

        st.warning("Zona de pruebas: puedes borrar el histórico de controles de Legionella.")

        confirmar_borrado = st.checkbox(
            "Confirmo que quiero borrar el histórico de controles Legionella",
            key="confirmar_borrar_historico_legionella"
        )

        if st.button("🗑️ Borrar histórico de controles", use_container_width=True):
            if not confirmar_borrado:
                st.error("Marca primero la casilla de confirmación.")
            else:
                try:
                    ejecutar("DELETE FROM legionella_registros")
                    st.success("Histórico de controles eliminado correctamente.")
                    st.rerun()
                except Exception as e:
                    st.error(f"Error al borrar histórico: {e}")

        st.markdown("---")

        df = leer_df("""
            SELECT fecha, centro, edificio, planta, instalacion, punto, tarea, tipo_control,
                   valor, valor_2, valor_3, valor_4, unidad, estado, resultado, operario, observaciones, foto
            FROM legionella_registros
            WHERE centro IS NOT NULL
              AND edificio IS NOT NULL
              AND punto IS NOT NULL
              AND tarea IS NOT NULL
            ORDER BY fecha DESC, id DESC
        """)

        if df.empty:
            st.info("No hay histórico todavía.")
        else:
            centro_f = st.selectbox("Filtrar centro", ["Todos"] + sorted(df["centro"].dropna().unique().tolist()))
            estado_f = st.selectbox("Filtrar estado", ["Todos"] + sorted(df["estado"].dropna().unique().tolist()))

            df_filtrado = df.copy()

            if centro_f != "Todos":
                df_filtrado = df_filtrado[df_filtrado["centro"] == centro_f]

            if estado_f != "Todos":
                df_filtrado = df_filtrado[df_filtrado["estado"] == estado_f]

            st.dataframe(df_filtrado, use_container_width=True, hide_index=True)
            st.markdown("### Detalle de controles")
            
            for _, row in df_filtrado.iterrows():
            
                with st.expander(
                    f"{row['fecha']} · {row['punto']} · {row['tarea']} · {row['estado']}"
                ):
            
                    st.write(f"**Resultado:** {row['resultado']}")

                    ubicacion_detalle = " · ".join(
                        [
                            str(valor).strip()
                            for valor in [
                                row.get("centro"),
                                row.get("edificio"),
                                row.get("planta"),
                                row.get("punto"),
                            ]
                            if pd.notna(valor)
                            and str(valor).strip()
                        ]
                    )

                    if ubicacion_detalle:
                        st.write(
                            f"📍 **Ubicación:** {ubicacion_detalle}"
                        )

            
                    if row["tarea"] == "Control punto terminal completo":
            
                        st.write(f"🌡️ **Temperatura AFS:** {row['valor']} ºC")
                        st.write(f"🧪 **Cloro residual:** {row['valor_2']} mg/L")
            
                        if pd.notna(row["valor_3"]):
                            st.write(f"🔥 **Temperatura ACS terminal:** {row['valor_3']} ºC")
                        else:
                            st.write("🔥 **Temperatura ACS terminal:** No registrada")
            
                    elif row["tarea"] == "Control AFS":
            
                        st.write(f"🌡️ **Temperatura AFS:** {row['valor']} ºC")
                        st.write(f"🧪 **Cloro residual:** {row['valor_2']} mg/L")
            
                    elif row["tarea"] == "Control ACS terminal":

                        if str(row.get("tipo_control") or "") == "Control ACS terminal mezclado":
                            st.write(
                                f"🚿 **Temperatura terminal ACS mezclado:** "
                                f"{row['valor']} ºC"
                            )
                            st.caption(
                                "Punto aguas abajo de válvula mezcladora. "
                                "Sin consigna automática general de 50 ºC."
                            )
                        else:
                            st.write(
                                f"🔥 **Temperatura ACS terminal:** "
                                f"{row['valor']} ºC"
                            )

                    elif row["tarea"] == "Control sala ACS":

                        st.write(f"🔥 **Acumulador:** {row['valor']} ºC")
                        st.write(f"➡️ **Impulsión ACS:** {row['valor_2']} ºC")

                        if pd.notna(row.get("valor_3")):
                            st.write(f"🔄 **Retorno ACS:** {row['valor_3']} ºC")
                        else:
                            st.caption(
                                "Sin retorno principal en esta instalación."
                            )

                    elif row["tarea"] == "Revisión trimestral acumulador ACS":



                        if float(row["valor"] or 0) == 1:


                            st.success("✅ Revisión trimestral acumulador ACS correcta")


                        else:


                            st.warning(


                                "⚠️ Revisión trimestral acumulador ACS con deficiencias"


                            )



                    elif row["tarea"] == "Control válvula termostática":



                        st.write(f"🔥 **Entrada ACS válvula:** {row['valor']} ºC")


                        st.write(f"🚿 **Salida mezclada:** {row['valor_2']} ºC")

                    elif row["tarea"] == "Control circuito duchas mezclado":

                        vmt_01 = float(row["valor"])
                        rt_01 = float(row["valor_2"])
                        vmt_02 = float(row["valor_3"])
                        rt_02 = float(row["valor_4"])

                        st.write(f"🚿 **VMT-01 salida chicas:** {vmt_01:.1f} ºC")
                        st.write(f"🔄 **RT-01 retorno chicas:** {rt_01:.1f} ºC")
                        st.write(f"📉 **ΔT chicas:** {vmt_01 - rt_01:.1f} ºC")
                        st.write(f"🚿 **VMT-02 salida chicos:** {vmt_02:.1f} ºC")
                        st.write(f"🔄 **RT-02 retorno chicos:** {rt_02:.1f} ºC")
                        st.write(f"📉 **ΔT chicos:** {vmt_02 - rt_02:.1f} ºC")
            
                    else:
            
                        valor2 = "" if pd.isna(row["valor_2"]) else row["valor_2"]
            
                        st.write(f"**Valor:** {row['valor']} {valor2}")
                        st.write(f"**Unidad:** {row['unidad']}")
            
                    st.write(f"👷 **Operario:** {row['operario']}")
            
                    if row["observaciones"]:
                        st.write(f"📝 **Observaciones:** {row['observaciones']}")
            
                    if row.get("foto"):
                        try:
                            st.image(
                                row["foto"],
                                caption=f"{row['fecha']} · {row['punto']} · {row['tarea']}",
                                width=300
                            )
                        except Exception:
                            pass              

            csv = df_filtrado.to_csv(index=False).encode("utf-8-sig")
            st.download_button(
                "Descargar histórico CSV",
                data=csv,
                file_name="historico_legionella.csv",
                mime="text/csv",
            )

    with tab7:
        st.markdown("### Incidencias Legionella")
    
        df = leer_df("""
            SELECT id, fecha_apertura, centro, edificio, punto, tarea, descripcion,
                   estado, prioridad, operario, fecha_cierre, observaciones_cierre
            FROM legionella_incidencias
            WHERE centro IS NOT NULL
              AND edificio IS NOT NULL
              AND punto IS NOT NULL
              AND tarea IS NOT NULL
            ORDER BY fecha_apertura DESC, id DESC
        """)
    
        if df.empty:
            st.success("No hay incidencias de Legionella.")
    
        else:
            # =====================================================
            # SELECCIÓN MÚLTIPLE PARA BORRADO
            # =====================================================
            st.markdown("#### 🗂️ Listado de incidencias")
    
            df_editor = df.copy()
            df_editor.insert(0, "Seleccionar", False)
    
            columnas_editor = [
                "Seleccionar",
                "id",
                "fecha_apertura",
                "centro",
                "edificio",
                "punto",
                "tarea",
                "descripcion",
                "estado",
                "prioridad",
                "operario",
                "fecha_cierre",
                "observaciones_cierre",
            ]
    
            editado = st.data_editor(
                df_editor[columnas_editor],
                use_container_width=True,
                hide_index=True,
                disabled=[
                    "id",
                    "fecha_apertura",
                    "centro",
                    "edificio",
                    "punto",
                    "tarea",
                    "descripcion",
                    "estado",
                    "prioridad",
                    "operario",
                    "fecha_cierre",
                    "observaciones_cierre",
                ],
                column_config={
                    "Seleccionar": st.column_config.CheckboxColumn(
                        "✓",
                        help="Marca las incidencias de Legionella que quieras borrar.",
                        default=False,
                    )
                },
                key="editor_incidencias_legionella",
            )
    
            seleccionadas = editado[
                editado["Seleccionar"] == True
            ].copy()
    
            ids_seleccionados = (
                seleccionadas["id"]
                .dropna()
                .astype(int)
                .tolist()
            )
    
            if ids_seleccionados:
                cantidad = len(ids_seleccionados)
    
                st.warning(
                    f"Has seleccionado **{cantidad} incidencia(s) de Legionella**."
                )
    
                st.info(
                    "Este borrado elimina únicamente las incidencias seleccionadas. "
                    "No modifica puntos, planificación, controles registrados ni OT."
                )
    
                confirmar_borrado_leg = st.checkbox(
                    f"Confirmo borrar definitivamente {cantidad} incidencia(s)",
                    key="confirmar_borrado_incidencias_legionella",
                )
    
                if st.button(
                    f"🗑️ Borrar seleccionadas ({cantidad})",
                    use_container_width=True,
                    type="primary",
                    key="borrar_incidencias_legionella_seleccionadas",
                ):
                    if not confirmar_borrado_leg:
                        st.error(
                            "Marca primero la casilla de confirmación."
                        )
                    else:
                        try:
                            conn = conectar()
                            cur = conn.cursor()
    
                            for incidencia_id in ids_seleccionados:
                                cur.execute(
                                    adaptar_sql("""
                                        DELETE FROM legionella_incidencias
                                        WHERE id = ?
                                    """),
                                    (int(incidencia_id),),
                                )
    
                            conn.commit()
                            conn.close()
    
                            st.cache_data.clear()
    
                            st.success(
                                f"Se han eliminado {cantidad} incidencia(s) de Legionella."
                            )
                            st.rerun()
    
                        except Exception as e:
                            try:
                                conn.rollback()
                                conn.close()
                            except Exception:
                                pass
    
                            st.error(
                                f"Error al borrar incidencias de Legionella: {e}"
                            )
    
            st.markdown("---")
    
            # =====================================================
            # CIERRE DE INCIDENCIAS ABIERTAS
            # =====================================================
            abiertas = df[df["estado"] == "Abierta"]
    
            if not abiertas.empty:
                st.markdown("### Cerrar incidencia")
    
                incidencia_id = st.selectbox(
                    "Incidencia abierta",
                    abiertas["id"].tolist(),
                    key="cerrar_incidencia_legionella_id",
                )
    
                obs_cierre = st.text_area(
                    "Observaciones de cierre",
                    key=f"cerrar_incidencia_legionella_obs_{incidencia_id}",
                )
    
                if st.button(
                    "Cerrar incidencia",
                    key="cerrar_incidencia_legionella_boton",
                ):
                    ejecutar(
                        """
                        UPDATE legionella_incidencias
                        SET estado = 'Cerrada',
                            fecha_cierre = ?,
                            observaciones_cierre = ?
                        WHERE id = ?
                        """,
                        (
                            datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                            obs_cierre,
                            int(incidencia_id),
                        ),
                    )
    
                    st.success("Incidencia cerrada.")
                    st.rerun()

    with tab8:
        st.markdown("### Informe inspección Legionella")

        col1, col2 = st.columns(2)

        fecha_inicio = col1.date_input(
            "Fecha inicio",
            value=date.today().replace(day=1),
            key="legionella_informe_inicio"
        )

        fecha_fin = col2.date_input(
            "Fecha fin",
            value=date.today(),
            key="legionella_informe_fin"
        )

        if fecha_inicio > fecha_fin:
            st.error("La fecha de inicio no puede ser posterior a la fecha fin.")
        else:
            col_p9, col_p22 = st.columns(2)

            with col_p9:
                if st.button("📘 Generar libro Pearson 9", use_container_width=True):
                    generar_informe_legionella(
                        fecha_inicio,
                        fecha_fin,
                        "Pearson 9"
                    )

            with col_p22:
                if st.button("📘 Generar libro Pearson 22", use_container_width=True):
                    generar_informe_legionella(
                        fecha_inicio,
                        fecha_fin,
                        "Pearson 22"
                    )
