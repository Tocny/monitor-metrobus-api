"""
Tests de frecuencias: el cálculo (frecuencias_repository) y su exposición
en GET /estaciones/{stop_id}/estado.

Casos cubiertos:
    1. El cálculo promedia los intervalos entre pasos consecutivos que caen
       dentro de la ventana de análisis, e ignora los de fuera.
    2. /estado muestra una frecuencia recién calculada.
    3. /estado NO muestra una frecuencia que el worker dejó de recalcular
       (p. ej. la de la hora pico, consultada de noche).

Dependencias:
    - pytest.
    - Fixtures conn, client y datos_base de conftest.py.
"""

from datetime import datetime, timedelta, timezone

import pytest

from app.repositories.frecuencias_repository import calcular_y_guardar_frecuencias


async def test_calculo_promedia_intervalos_de_la_ventana(conn, datos_base):
    """
    Pasos hace 20, 16 y 10 minutos: intervalos de 4 y 6 -> promedio 5.
    El paso de hace 45 minutos queda fuera de la ventana de 30 y no cuenta.
    """
    ahora = datetime.now(timezone.utc)
    for i, hace_minutos in enumerate([45, 20, 16, 10]):
        await conn.execute(
            """
            INSERT INTO pasos_registrados (estacion_id, route_id, vehicle_id, detectado_en)
            VALUES ('est001', 'r001', $1, $2)
            """,
            f"v{i}",
            ahora - timedelta(minutes=hace_minutos),
        )

    await calcular_y_guardar_frecuencias(conn, 30)

    intervalo = await conn.fetchval(
        "SELECT intervalo_minutos FROM frecuencias WHERE estacion_id = 'est001' AND route_id = 'r001'"
    )
    assert intervalo == pytest.approx(5.0)


async def _guardar_frecuencia(conn, route_id: str, intervalo: float, hace_minutos: int):
    """Guarda una frecuencia de est001 calculada hace `hace_minutos`."""
    await conn.execute(
        """
        INSERT INTO frecuencias (estacion_id, route_id, intervalo_minutos, calculado_en)
        VALUES ('est001', $1, $2, NOW() - make_interval(mins => $3))
        """,
        route_id,
        intervalo,
        hace_minutos,
    )


async def test_estado_muestra_frecuencia_reciente_y_oculta_la_vieja(client, conn, datos_base):
    """
    r001 se recalculó hace 1 minuto: se muestra.
    r002 se calculó por última vez ayer: se devuelve como null.
    """
    await _guardar_frecuencia(conn, "r001", 4.0, hace_minutos=1)
    await _guardar_frecuencia(conn, "r002", 7.0, hace_minutos=24 * 60)

    resp = await client.get("/estaciones/est001/estado")

    assert resp.status_code == 200
    rutas = {r["route_id"]: r for r in resp.json()["rutas"]}
    assert rutas["r001"]["frecuencia_minutos"] == pytest.approx(4.0)
    assert rutas["r002"]["frecuencia_minutos"] is None
