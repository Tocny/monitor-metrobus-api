"""
Punto de entrada del worker, en un proceso separado de la API.

    python -m app.worker_main

Corre el polling del feed GTFS-RT y el recálculo de frecuencias. Separarlo
de la API permite reiniciar o escalar la API sin cortar la detección de
pasos, y evita que cada réplica de la API levante su propio worker.

Debe correr UNA sola instancia: cada worker consulta a SONDA y procesa el
feed completo, así que dos instancias duplican el trabajo y la carga.

El estado de cada ciclo se guarda en la tabla estado_worker, que es donde
lo lee /health.
"""

import asyncio
import logging
import signal

from app.db.session import close_pool, init_models
from app.services.worker import detener_worker, iniciar_worker

logger = logging.getLogger(__name__)


async def main(detener: asyncio.Event | None = None) -> None:
    """
    Arranca los workers y los mantiene corriendo hasta que haya que apagar.

    Al apagar cancela las tareas y cierra el pool, así un `docker stop`
    termina de inmediato en vez de esperar al SIGKILL.

    Args:
        detener: Evento que indica cuándo apagar. Por defecto lo activan
            SIGINT y SIGTERM (Ctrl+C, docker stop). Los tests pasan uno propio.
    """
    if detener is None:
        detener = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, detener.set)

    await init_models()
    await iniciar_worker()
    try:
        await detener.wait()
        logger.info("Señal de apagado recibida.")
    finally:
        await detener_worker()
        await close_pool()


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )
    asyncio.run(main())
