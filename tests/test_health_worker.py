"""
Tests del estado del worker de polling y su reflejo en /health.

Casos cubiertos:
    1. Un ciclo exitoso actualiza el estado (ok, vehículos, duración).
    2. Si falla la descarga del feed, el estado NO se actualiza.
    3. Un último ciclo exitoso demasiado viejo cuenta como worker caído.
    4. /health responde "degraded" cuando el worker no ha completado ciclos,
       aunque la base de datos esté bien.

Dependencias:
    - pytest, pytest-mock.
    - Fixture client de conftest.py.
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest

from app.entities.vehiculo import Vehiculo
from app.services import worker


@pytest.fixture(autouse=True)
def estado_limpio(monkeypatch):
    """Cada test arranca como si el worker nunca hubiera completado un ciclo."""
    monkeypatch.setattr(worker, "_ultimo_ciclo_ok", None)
    monkeypatch.setattr(worker, "_vehiculos_ultimo_ciclo", 0)
    monkeypatch.setattr(worker, "_duracion_ultimo_ciclo", None)


def _pool_falso():
    """Pool cuyo acquire() funciona como `async with` y entrega una conexión falsa."""
    return MagicMock()


async def test_ciclo_exitoso_actualiza_el_estado(mocker):
    vehiculos = [
        Vehiculo(vehicle_id=f"v{i}", route_id="r001", lat=19.4, lon=-99.1, timestamp=0)
        for i in range(3)
    ]
    mocker.patch("app.services.worker.obtener_vehiculos_actuales", return_value=vehiculos)
    mocker.patch("app.services.worker._detectar_paso")
    mocker.patch("app.services.worker.upsert_vehiculo")

    await worker._ciclo_polling(_pool_falso())

    estado = worker.estado_polling()
    assert estado["ok"] is True
    assert estado["vehiculos"] == 3
    assert estado["duracion_ciclo_segundos"] is not None


async def test_fallo_del_feed_no_actualiza_el_estado(mocker):
    mocker.patch(
        "app.services.worker.obtener_vehiculos_actuales",
        side_effect=RuntimeError("SONDA no responde"),
    )

    await worker._ciclo_polling(_pool_falso())

    estado = worker.estado_polling()
    assert estado["ok"] is False
    assert estado["ultimo_ciclo"] is None


def test_ultimo_ciclo_demasiado_viejo_cuenta_como_caido(monkeypatch):
    monkeypatch.setattr(
        worker, "_ultimo_ciclo_ok", datetime.now(timezone.utc) - timedelta(minutes=10)
    )

    assert worker.estado_polling()["ok"] is False


async def test_health_degradado_si_el_worker_no_ha_completado_ciclos(client, mocker):
    mocker.patch("app.api.routes.health.check_db_connection", return_value=True)

    resp = await client.get("/health")

    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "degraded"
    assert data["database_connected"] is True
    assert data["worker"]["ok"] is False
    assert data["worker"]["ultimo_ciclo"] is None
