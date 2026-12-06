import streamlit as st
from datetime import date
from modules.planificacion_manual import obtener_plan, guardar_plan


def pantalla_planificacion_manual(ordenes):
    st.subheader("📅 Planificación manual")
    if str(st.session_state.get("rol", "")).strip().lower() not in ("admin", "administrador", "administracion", "administración", "adminitracion", "adminitración", "responsable"):
        return
    operarios = sorted({str(o[10]) for o in ordenes if o[10]})
    if not operarios:
        st.info("No hay operarios con órdenes activas.")
        return
    operario = st.selectbox("Operario", operarios, key="pm_admin_operario")
    fecha = st.date_input("Fecha de trabajo", date.today(), key="pm_admin_fecha")
    disponibles = {str(o[1]): o for o in ordenes if o[10] == operario and o[3] in ("Abierta", "En curso", "En pausa", "En ejecución")}
    try:
        guardadas = obtener_plan(fecha, operario)
    except Exception as exc:
        st.warning(f"Planificación no disponible: {exc}")
        return
    clave = f"pm_seleccion_{fecha}_{operario}"
    if clave not in st.session_state:
        st.session_state[clave] = [n for n in guardadas if n in disponibles]
    st.session_state[clave] = [n for n in st.session_state[clave] if n in disponibles]
    seleccion = st.multiselect("Seleccionar órdenes", list(disponibles), key=clave, format_func=lambda n: f"{n} · {disponibles[n][7]} · {disponibles[n][2]}")

    def mover(numero, desplazamiento):
        secuencia = list(st.session_state[clave])
        if numero not in secuencia:
            return
        origen = secuencia.index(numero)
        destino = origen + desplazamiento
        if 0 <= destino < len(secuencia):
            secuencia[origen], secuencia[destino] = secuencia[destino], secuencia[origen]
            st.session_state[clave] = secuencia

    st.markdown("**Orden de ejecución**")
    for i, n in enumerate(seleccion):
        detalle, subir, bajar = st.columns([8, 1, 1])
        detalle.write(f"{i + 1}. {n} · {disponibles[n][7]} · {disponibles[n][2]}")
        subir.button("↑", key=f"{clave}_subir_{n}", disabled=i == 0, on_click=mover, args=(n, -1), help="Subir orden")
        bajar.button("↓", key=f"{clave}_bajar_{n}", disabled=i == len(seleccion) - 1, on_click=mover, args=(n, 1), help="Bajar orden")
    st.caption("Usa las flechas y guarda la planificación para publicar la nueva secuencia. Las urgencias y el Corazón siguen visibles.")
    if st.button("Guardar planificación", key="pm_guardar"):
        try:
            guardar_plan(fecha, operario, seleccion)
            st.success("Planificación guardada.")
        except Exception as exc:
            st.error(str(exc))


def mostrar_plan_operario(operario, ordenes, abrir, clave):
    try:
        numeros = obtener_plan(date.today(), operario)
    except Exception:
        st.caption("Planificación manual no disponible.")
        return
    por_numero = {str(o.get("numero_ot")): o for o in ordenes if o.get("_ejecutable", True) and str(o.get("estado") or "") in ("Abierta", "En curso", "En pausa", "En ejecución")}
    pendientes = [por_numero[n] for n in numeros if n in por_numero]
    if not pendientes:
        return
    with st.expander(f"📅 Mi planificación de hoy · {len(pendientes)} pendientes", expanded=True):
        st.caption("Plan de administración. Atiende primero las urgencias y los controles sanitarios que correspondan.")
        for i, ot in enumerate(pendientes, 1):
            st.write(f"{i}. {ot.get('numero_ot')} · {ot.get('espacio')} · {ot.get('descripcion')}")
            st.button("▶ Abrir OT", key=f"pm_{clave}_{ot.get('id')}", on_click=abrir, args=(ot,))
