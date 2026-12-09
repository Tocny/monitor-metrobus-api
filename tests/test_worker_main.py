"""
Tests del arranque de procesos: el worker corre aparte de la API.

Casos cubiertos:
    1. worker_main arranca los workers y, al pedir el apagado, los detiene
       y cierra el pool.
    2. El lifespan de la API ya no levanta el worker (si lo hiciera, cada
       réplica de la API duplicaría el polling).
"""

import asyncio

from app import worker_main
from app.main import app, lifespan
from app.services import worker


async def test_worker_main_arranca_y_se_apaga_limpio(mocker):
    init = mocker.patch("app.worker_main.init_models")
    iniciar = mocker.patch("app.worker_main.iniciar_worker")
    detener = mocker.patch("app.worker_main.detener_worker")
    cerrar = mocker.patch("app.worker_main.close_pool")
    apagar = asyncio.Event()
    apagar.set()

    await worker_main.main(apagar)

    init.assert_awaited_once()
    iniciar.assert_awaited_once()
    detener.assert_awaited_once()
    cerrar.assert_awaited_once()


async def test_la_api_no_levanta_el_worker(mocker):
    mocker.patch("app.main.init_models")
    mocker.patch("app.main.close_pool")

    async with lifespan(app):
        assert worker._worker_polling_task is None
        assert worker._worker_frecuencias_task is None
