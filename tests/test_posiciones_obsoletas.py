"""
Tests del manejo de posiciones obsoletas (vehiculo_vigencia_minutos).

Una posición GPS con más antigüedad que la vigencia configurada se ignora:
    1. El worker no registra pasos a partir de ella (ej. GPS con el reloj
       en el año 2000, caso visto en los datos reales), pero sí conserva la
       estación en la que está el vehículo.
    2. Por eso, cuando el vehículo vuelve a reportar desde la misma
       estación, no se registra un paso falso.
    3. El endpoint /mapa/vehiculos no muestra el vehículo.

Dependencias:
    - pytest, pytest-mock.
    - Fixtures conn y client de conftest.py.
"""

import time
from datetime import datetime, timezone
from unittest.mock import AsyncMock

from app.core.config import get_settings
from app.entities.estacion import Estacion
from app.entities.vehiculo import VehiculoActual
from app.services.worker import _detectar_paso

TS_AÑO_2000 = 946_684_800  # 2000-01-01T00:00:00Z


async def test_posicion_vieja_no_genera_paso(conn, mocker):
    """
    Escenario: el vehículo está sobre la estación, pero su posición viene
    fechada en el año 2000. No debe registrarse ningún paso, pero la
    estación actual sí se conserva.
    """
    estacion = Estacion(stop_id="est001", nombre="Insurgentes", lat=19.4284, lon=-99.1677)
    vehiculo = VehiculoActual(
        vehicle_id="v001",
        route_id="r001",
        lat=19.4284,
        lon=-99.1677,
        feed_timestamp=TS_AÑO_2000,
        actualizado_en=datetime.now(timezone.utc),
    )
    mocker.patch("app.services.worker.get_vehiculo", return_value=None)
    mocker.patch("app.services.worker.get_estaciones_de_ruta", return_value=[estacion])
    mock_insertar = mocker.patch("app.services.worker.insertar_paso", new_callable=AsyncMock)

    await _detectar_paso(conn, vehiculo, {})

    mock_insertar.assert_not_called()
    assert vehiculo.estacion_actual_id == "est001"


async def test_volver_a_reportar_desde_la_misma_estacion_no_genera_paso(conn, mocker):
    """
    Escenario: un autobús detenido en la estación deja de actualizar su GPS
    (posición vieja) y luego vuelve a reportar sin haberse movido.
    No salió de la estación, así que no hay paso nuevo.
    """
    estacion = Estacion(stop_id="est001", nombre="Insurgentes", lat=19.4284, lon=-99.1677)
    hace_una_hora = int(time.time()) - 3600
    lectura_vieja = VehiculoActual(
        vehicle_id="v001", route_id="r001", lat=19.4284, lon=-99.1677,
        feed_timestamp=hace_una_hora,
    )
    lectura_nueva = VehiculoActual(
        vehicle_id="v001", route_id="r001", lat=19.4284, lon=-99.1677,
        feed_timestamp=int(time.time()),
    )
    mocker.patch("app.services.worker.get_estaciones_de_ruta", return_value=[estacion])
    mock_get_vehiculo = mocker.patch("app.services.worker.get_vehiculo", return_value=None)
    mock_insertar = mocker.patch("app.services.worker.insertar_paso", new_callable=AsyncMock)

    await _detectar_paso(conn, lectura_vieja, {})
    # El ciclo siguiente lee de la BD lo que guardó el anterior
    mock_get_vehiculo.return_value = lectura_vieja
    await _detectar_paso(conn, lectura_nueva, {})

    mock_insertar.assert_not_called()


async def test_mapa_vehiculos_oculta_posiciones_viejas(client, conn):
    """
    Escenario: en vehiculos_actuales hay un autobús con señal reciente,
    uno que dejó de reportar hace más de la vigencia y uno con reloj en
    el año 2000. El mapa solo debe mostrar el primero.
    """
    ahora = int(time.time())
    vigencia_s = get_settings().vehiculo_vigencia_minutos * 60
    await conn.executemany(
        """
        INSERT INTO vehiculos_actuales (vehicle_id, label, route_id, lat, lon, feed_timestamp)
        VALUES ($1, $2, 'r001', 19.4284, -99.1677, $3)
        """,
        [
            ("v_reciente", "100", ahora - 30),
            ("v_sin_senal", "200", ahora - vigencia_s - 60),
            ("v_reloj_2000", "300", TS_AÑO_2000),
        ],
    )

    resp = await client.get("/mapa/vehiculos")

    assert resp.status_code == 200
    ids = [f["properties"]["vehicle_id"] for f in resp.json()["features"]]
    assert ids == ["v_reciente"]
