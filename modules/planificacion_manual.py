from datetime import date
from database.db import conectar, _sql


def _tabla(cur):
    cur.execute("""CREATE TABLE IF NOT EXISTS planificacion_manual (
        fecha TEXT NOT NULL, operario TEXT NOT NULL, numero_ot TEXT NOT NULL,
        posicion INTEGER NOT NULL, PRIMARY KEY (fecha, operario, numero_ot))""")


def obtener_plan(fecha, operario):
    conn = conectar()
    try:
        cur = conn.cursor()
        _tabla(cur)
        cur.execute(_sql("SELECT numero_ot FROM planificacion_manual WHERE fecha=? AND operario=? ORDER BY posicion"), (str(fecha), operario))
        resultado = [r[0] for r in cur.fetchall()]
        conn.commit()
        return resultado
    finally:
        conn.close()


def guardar_plan(fecha, operario, numeros):
    date.fromisoformat(str(fecha))
    numeros = list(dict.fromkeys(numeros))
    conn = conectar()
    try:
        cur = conn.cursor()
        _tabla(cur)
        for numero in numeros:
            cur.execute(_sql("SELECT numero_ot FROM ordenes_trabajo WHERE numero_ot=? AND operario=? AND estado IN ('Abierta','En curso','En pausa','En ejecución')"), (numero, operario))
            if not cur.fetchone():
                raise ValueError(f"OT no disponible: {numero}")
        cur.execute(_sql("DELETE FROM planificacion_manual WHERE fecha=? AND operario=?"), (str(fecha), operario))
        for posicion, numero in enumerate(numeros, 1):
            cur.execute(_sql("INSERT INTO planificacion_manual (fecha,operario,numero_ot,posicion) VALUES (?,?,?,?)"), (str(fecha), operario, numero, posicion))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
