"""
Tests del estado del worker de polling y su reflejo en /health.

El worker corre en otro proceso que la API, así que su estado se guarda en
la tabla estado_worker y /health lo lee de ahí.

Casos cubiertos:
    1. Un ciclo exitoso guarda su resultado en la base de datos.
    2. Si falla la descarga del feed, el estado NO se actualiza.
    3. La tabla conserva una sola fila: cada ciclo reemplaza al anterior.
    4. Un último ciclo demasiado viejo, o ninguno, cuenta como worker caído.
    5. Si la base de datos no responde, estado_polling() no revienta.
    6. /health responde "degraded" cuando el worker no ha completado ciclos,
       aunque la base de datos esté bien.

Dependencias:
    - pytest, pytest-mock.
    - Fixtures conn y client de conftest.py.
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

from app.entities.estado_worker import EstadoWorker
from app.entities.vehiculo import Vehiculo
from app.repositories.estado_worker_repository import (
    get_estado_worker,
    guardar_estado_worker,
)
from app.services import worker


def _pool_con(conn):
    """Pool falso cuyo acquire() entrega la conexión del test (con rollback al final)."""
    pool = MagicMock()
    pool.acquire.return_value.__aenter__.return_value = conn
    return pool


async def test_ciclo_exitoso_guarda_el_estado(conn, mocker):
    vehiculos = [
        Vehiculo(vehicle_id=f"v{i}", route_id="r001", lat=19.4, lon=-99.1, timestamp=0)
        for i in range(3)
    ]
    mocker.patch("app.services.worker.obtener_vehiculos_actuales", return_value=vehiculos)
    mocker.patch("app.services.worker._detectar_paso")
    mocker.patch("app.services.worker.upsert_vehiculo")

    await worker._ciclo_polling(_pool_con(conn))

    estado = await get_estado_worker(conn)
    assert estado.vehiculos == 3
    resumen = worker._resumir_estado(estado)
    assert resumen["ok"] is True
    assert resumen["duracion_ciclo_segundos"] is not None


async def test_fallo_del_feed_no_actualiza_el_estado(conn, mocker):
    mocker.patch(
        "app.services.worker.obtener_vehiculos_actuales",
        side_effect=RuntimeError("SONDA no responde"),
    )

    await worker._ciclo_polling(_pool_con(conn))

    assert await get_estado_worker(conn) is None


async def test_cada_ciclo_reemplaza_al_anterior(conn):
    ahora = datetime.now(timezone.utc)
    await guardar_estado_worker(conn, EstadoWorker(ultimo_ciclo=ahora, vehiculos=800, duracion_ciclo_segundos=2.0))
    await guardar_estado_worker(conn, EstadoWorker(ultimo_ciclo=ahora, vehiculos=835, duracion_ciclo_segundos=2.4))

    assert await conn.fetchval("SELECT count(*) FROM estado_worker") == 1
    assert (await get_estado_worker(conn)).vehiculos == 835


def test_ultimo_ciclo_demasiado_viejo_cuenta_como_caido():
    viejo = EstadoWorker(
        ultimo_ciclo=datetime.now(timezone.utc) - timedelta(minutes=10),
        vehiculos=835,
        duracion_ciclo_segundos=2.0,
    )

    assert worker._resumir_estado(viejo)["ok"] is False


def test_sin_ciclos_cuenta_como_caido():
    resumen = worker._resumir_estado(None)

    assert resumen["ok"] is False
    assert resumen["ultimo_ciclo"] is None


async def test_estado_polling_sin_base_de_datos_no_revienta(mocker):
    mocker.patch("app.services.worker.get_pool", side_effect=ConnectionRefusedError("bd caída"))

    assert (await worker.estado_polling())["ok"] is False


async def test_health_degradado_si_el_worker_no_ha_completado_ciclos(client, conn, mocker):
    mocker.patch("app.api.routes.health.check_db_connection", return_value=True)
    mocker.patch("app.services.worker.get_pool", return_value=_pool_con(conn))

    resp = await client.get("/health")

    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "degraded"
    assert data["database_connected"] is True
    assert data["worker"]["ok"] is False
    assert data["worker"]["ultimo_ciclo"] is None
