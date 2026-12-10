"""
Tests del cálculo de tiempos de tramo (base del ETA).

Usan la ruta r001 de datos_base: est001 (orden 1) -> est002 (orden 2).

Casos cubiertos:
    1. El tiempo del tramo es la mediana de los recorridos del mismo autobús.
    2. Se descartan: esperas de más del tope (terminal), pares que no son
       estaciones consecutivas en el orden de la ruta, y pasos fuera de la
       ventana.
    3. Un tramo sin pasos nuevos conserva su último valor.
"""

import pytest

from app.repositories.tiempos_tramo_repository import calcular_y_guardar_tiempos_tramo

VENTANA_MIN = 60
TOPE_S = 20 * 60


async def _paso(conn, vehicle_id, estacion_id, hace, route_id="r001"):
    """Inserta un paso ocurrido hace `hace` (intervalo de Postgres, ej. '10 min')."""
    await conn.execute(
        """
        INSERT INTO pasos_registrados (estacion_id, route_id, vehicle_id, detectado_en)
        VALUES ($1, $2, $3, NOW() - $4::text::interval)
        """,
        estacion_id, route_id, vehicle_id, hace,
    )


async def _tramo(conn, route_id="r001", origen="est001"):
    return await conn.fetchrow(
        "SELECT * FROM tiempos_tramo WHERE route_id = $1 AND estacion_origen = $2",
        route_id, origen,
    )


async def test_mediana_de_los_recorridos_del_mismo_autobus(conn, datos_base):
    # Tres autobuses recorren est001 -> est002 en 180 s, 240 s y 600 s.
    await _paso(conn, "v1", "est001", "20 min"); await _paso(conn, "v1", "est002", "17 min")
    await _paso(conn, "v2", "est001", "12 min"); await _paso(conn, "v2", "est002", "8 min")
    await _paso(conn, "v3", "est001", "15 min"); await _paso(conn, "v3", "est002", "5 min")

    await calcular_y_guardar_tiempos_tramo(conn, VENTANA_MIN, TOPE_S)

    tramo = await _tramo(conn)
    assert tramo["estacion_destino"] == "est002"
    assert tramo["segundos"] == pytest.approx(240)
    assert tramo["muestras"] == 3


async def test_descarta_lo_que_no_es_un_recorrido_del_tramo(conn, datos_base):
    # Válido: 120 s.
    await _paso(conn, "ok", "est001", "10 min"); await _paso(conn, "ok", "est002", "8 min")
    # Espera de 25 min (más que el tope): terminal o autobús que dejó de reportar.
    await _paso(conn, "terminal", "est001", "50 min"); await _paso(conn, "terminal", "est002", "25 min")
    # Al revés del orden de la ruta (est002 -> est001 en r001).
    await _paso(conn, "reves", "est002", "10 min"); await _paso(conn, "reves", "est001", "9 min")
    # Fuera de la ventana de 60 min.
    await _paso(conn, "viejo", "est001", "3 hours"); await _paso(conn, "viejo", "est002", "175 min")

    await calcular_y_guardar_tiempos_tramo(conn, VENTANA_MIN, TOPE_S)

    tramo = await _tramo(conn)
    assert tramo["segundos"] == pytest.approx(120)
    assert tramo["muestras"] == 1


async def test_sin_pasos_nuevos_conserva_el_ultimo_valor(conn, datos_base):
    await conn.execute(
        """
        INSERT INTO tiempos_tramo (route_id, estacion_origen, estacion_destino, segundos, muestras, calculado_en)
        VALUES ('r001', 'est001', 'est002', 300, 7, NOW() - interval '1 day')
        """
    )

    await calcular_y_guardar_tiempos_tramo(conn, VENTANA_MIN, TOPE_S)

    tramo = await _tramo(conn)
    assert tramo["segundos"] == 300
    assert tramo["muestras"] == 7
