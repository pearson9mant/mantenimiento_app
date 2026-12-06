import html
import time

import streamlit as st
import pandas as pd

from modules.colegio_vivo import obtener_colegio_vivo
from modules.ordenes import obtener_periodos_ot
from modules.corazon_sistema import (
    buscar_antecedente_similar_corazon,
    construir_prioridades_globales,
    latido_corazon,
)

from ui.ui_edificio_vivo import (
    css_edificio_vivo,
    normalizar_centro,
    normalizar_edificio,
    normalizar_planta,
    pintar_campus_operario,
    volver_colegio_vivo,
)



@st.fragment(run_every="30s")
def _latido_nativo_colegio_vivo():
    """
    Refresco nativo de Streamlit para Colegio Vivo.

    El primer render no recarga la app.
    A partir de ahí, cada ~30 segundos fuerza un rerun completo
    para recoger nuevas incidencias/OT sin usar streamlit_autorefresh.

    Este fragmento solo existe mientras Colegio Vivo está visible,
    por lo que no interfiere cuando el operario ya está trabajando
    dentro de una OT.
    """
    ahora = time.time()
    clave = "_colegio_vivo_ultimo_refresco_nativo"
    ultimo = st.session_state.get(clave)

    if ultimo is None:
        st.session_state[clave] = ahora
        return

    if ahora - float(ultimo) >= 28:
        st.session_state[clave] = ahora
        st.rerun()


ORDEN_PRIORIDAD = {
    "urgente": 0,
    "alta": 1,
    "media": 2,
    "baja": 3,
}


MAPA_OPERARIO_CENTRO = {
    "J.A. Almeda": "Pearson 22",
    "Luis Lozano": "Pearson 9",
    "Abel Vasquez": "Pearson 22",
}


def _todas_las_ordenes(colegio):
    ordenes = []

    for centro_datos in colegio:
        nombre_centro = centro_datos.get(
            "centro",
            "",
        )

        for edificio_datos in centro_datos.get(
            "edificios",
            [],
        ):
            nombre_edificio = edificio_datos.get(
                "nombre",
                "",
            )

            for planta_datos in edificio_datos.get(
                "plantas",
                [],
            ):
                nombre_planta = planta_datos.get(
                    "nombre",
                    "",
                )

                ordenes_planta = planta_datos.get(
                    "ordenes_ejecutables",
                    [],
