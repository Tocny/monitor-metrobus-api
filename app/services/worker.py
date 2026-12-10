"""
Service: worker de polling.

Contiene el ciclo de monitoreo cada 30 segundos para
detectar el paso de vehículos por estaciones y actualizar la última
posición conocida de cada vehículo.

Flujo principal:
    1. Obtiene posiciones de autobuses desde el feed (vía metrobus_client).
    2. Para cada autobús, calcula si está dentro del radio de una estación
       de su ruta (usando distancia_metros).
    3. Si el autobús entró en el radio (y antes no estaba), registra un "paso"
       en la tabla pasos_registrados (vía pasos_repository).
    4. Actualiza la última posición conocida del autobús en vehiculos_actuales
       (vía vehiculos_repository).
    5. Espera 30 segundos y repite.

El worker corre en su propio proceso (app/worker_main.py), separado de la
API. Dentro de ese proceso, el polling y las frecuencias son dos tareas
asíncronas.

Dependencias:
    - app.services.metrobus_client: Descarga y parsea el feed GTFS-RT.
    - app.repositories.*: Operaciones de base de datos.
    - app.services.geo: Cálculo de distancias Haversine.
    - app.core.config: Configuración.
"""

import asyncio
import logging
import time
from datetime import datetime, timezone

import asyncpg

from app.core.config import get_settings
from app.db.session import get_pool
from app.entities.estado_worker import EstadoWorker
from app.entities.paso import PasoRegistrado
from app.entities.vehiculo import VehiculoActual
from app.repositories.estaciones_repository import get_estaciones_de_ruta
from app.repositories.estado_worker_repository import (
    get_estado_worker,
    guardar_estado_worker,
)
from app.repositories.pasos_repository import insertar_paso
from app.repositories.vehiculos_repository import get_vehiculo, upsert_vehiculo
from app.services.geo import distancia_metros
from app.services.metrobus_client import obtener_vehiculos_actuales
from app.services.eta_service import recalcular_tiempos_tramo
from app.services.frecuencias_service import recalcular_frecuencias

logger = logging.getLogger(__name__)
settings = get_settings()

_worker_polling_task: asyncio.Task | None = None
_worker_frecuencias_task: asyncio.Task | None = None
"""
Referencia a las tareas asíncrona de los workers, para poder cancelarlas
limpiamente al apagar la aplicación.
"""


# Lógica de detección de pasos

async def _detectar_paso(
    conn: asyncpg.Connection,
    vehiculo_nuevo: VehiculoActual,
    cache_estaciones: dict,
) -> None:
    """
    Detecta si un vehículo ha pasado por una estación.

    Compara la posición actual del vehículo contra las estaciones de su ruta.
    Si el vehículo entró en el radio de una estación y antes no estaba en
    ninguna, registra un paso en la base de datos.

    La lógica se basa en la transición FUERA -> DENTRO del radio de la
    estación para evitar registrar pasos duplicados si el vehículo se
    queda detenido en la estación.

    Args:
        conn: Conexión activa a PostgreSQL.
        vehiculo_nuevo: Vehículo con la posición actual.
        cache_estaciones: Diccionario en memoria para cachear las estaciones
            de cada ruta.

    Raises:
        ValueError: Si el vehículo no tiene route_id (se maneja).
        DatabaseError: Si falla la consulta a la base de datos .

    Afecta:
        - Actualiza vehiculo_nuevo.estacion_actual_id con la estación
          encontrada (o None si está fuera de toda estación).
        - Inserta un registro en pasos_registrados si detecta un paso.
    """
    route_id = vehiculo_nuevo.route_id
    if not route_id:
        return

    # Cargar estaciones de la ruta
    if route_id not in cache_estaciones:
        cache_estaciones[route_id] = await get_estaciones_de_ruta(conn, route_id)

    estaciones = cache_estaciones[route_id]
    if not estaciones:
        return

    # Encontrar la estación más cercana dentro del radio. Se recorren todas:
    # si dos estaciones de la ruta quedan dentro del radio, quedarse con la
    # primera hacía que el vehículo "brincara" entre ellas con el ruido del GPS.
    estacion_actual_id = None
    menor_distancia = settings.station_radius_meters
    for est in estaciones:
        distancia = distancia_metros(
            vehiculo_nuevo.lat, vehiculo_nuevo.lon, est.lat, est.lon
        )
        if distancia <= menor_distancia:
            menor_distancia = distancia
            estacion_actual_id = est.stop_id

    vehiculo_nuevo.estacion_actual_id = estacion_actual_id

    # Obtener estado anterior del vehículo
    vehiculo_anterior = await get_vehiculo(conn, vehiculo_nuevo.vehicle_id)
    estacion_anterior_id = vehiculo_anterior.estacion_actual_id if vehiculo_anterior else None

    # Transición FUERA -> DENTRO: paso confirmado
    if estacion_actual_id and estacion_anterior_id != estacion_actual_id:
        # Una posición vieja no sirve para fechar un paso: puede ser un autobús
        # que dejó de reportar o un GPS con el reloj desfasado (en los datos
        # reales hay posiciones fechadas en el año 2000). La estación actual sí
        # se actualiza arriba aunque la posición sea vieja: si se dejara en None,
        # al volver a reportar desde la misma estación se registraría un paso falso.
        antiguedad_segundos = datetime.now(timezone.utc).timestamp() - vehiculo_nuevo.feed_timestamp
        if antiguedad_segundos > settings.vehiculo_vigencia_minutos * 60:
            return

        paso = PasoRegistrado(
            estacion_id=estacion_actual_id,
            route_id=route_id,
            vehicle_id=vehiculo_nuevo.vehicle_id,
            label=vehiculo_nuevo.label,
            detectado_en=datetime.fromtimestamp(
                vehiculo_nuevo.feed_timestamp, tz=timezone.utc
            ),
        )
        if await insertar_paso(conn, paso):
            logger.info(
                "Paso confirmado: vehiculo=%s label=%s estacion=%s ruta=%s",
                vehiculo_nuevo.vehicle_id,
                vehiculo_nuevo.label,
                estacion_actual_id,
                route_id,
            )


# Ciclo principal

async def _ciclo_polling(pool: asyncpg.Pool) -> None:
    """
    Ejecuta una iteración completa del worker (descarga y procesamiento).

    Obtiene los vehículos del feed, actualiza su posición y detecta pasos.
    Si se registra un error, se aborta el ciclo (no se procesan vehículos
    hasta la siguiente iteración).

    Si el ciclo termina bien, guarda su resultado en la tabla estado_worker
    (lo lee /health a través de estado_polling()).

    Args:
        pool: Pool de conexiones a PostgreSQL.
    """
    inicio = time.monotonic()

    try:
        vehiculos = await obtener_vehiculos_actuales()
    except Exception as e:
        logger.error("Error al obtener el feed: %s", e)
        return

    ahora = datetime.now(timezone.utc)
    cache_estaciones: dict = {}

    async with pool.acquire() as conn:
        for v in vehiculos:
            try:
                vehiculo_actual = VehiculoActual(
                    vehicle_id=v.vehicle_id,
                    label=v.label,
                    route_id=v.route_id,
                    lat=v.lat,
                    lon=v.lon,
                    velocidad=v.velocidad,
                    feed_timestamp=v.timestamp,
                    actualizado_en=ahora,
                )
                await _detectar_paso(conn, vehiculo_actual, cache_estaciones)
                await upsert_vehiculo(conn, vehiculo_actual)
            except Exception as e:
                logger.error("Error procesando vehiculo %s: %s", v.vehicle_id, e)

        estado = EstadoWorker(
            ultimo_ciclo=datetime.now(timezone.utc),
            vehiculos=len(vehiculos),
            duracion_ciclo_segundos=time.monotonic() - inicio,
        )
        await guardar_estado_worker(conn, estado)

    logger.debug(
        "Ciclo completado: %d vehiculos procesados en %.2fs.",
        estado.vehiculos,
        estado.duracion_ciclo_segundos,
    )


async def _loop_polling() -> None:
    """
    Bucle que ejecuta _ciclo_polling() cada polling_interval_seconds.

    Se ejecuta como una tarea asíncrona en segundo plano. La función
    iniciar_worker() la lanza, y detener_worker() la termina.

    El bucle captura excepciones a nivel de ciclo, pero si _ciclo_polling() falla
    de forma inesperada, el error se loguea y el bucle continúa.
    """
    pool = await get_pool()
    logger.info(
        "Worker iniciado. Intervalo: %ds, radio: %dm.",
        settings.polling_interval_seconds,
        settings.station_radius_meters,
    )
    while True:
        try:
            await _ciclo_polling(pool)
        except Exception:
            # Sin esto, un error fuera del manejo por vehículo (p. ej. que
            # Postgres se reinicie y pool.acquire() falle) terminaba la tarea
            # y el worker quedaba detenido sin avisar.
            logger.exception("Error inesperado en el ciclo de polling")
        await asyncio.sleep(settings.polling_interval_seconds)

async def _loop_frecuencias() -> None:
    """
    Bucle del worker de frecuencias y tiempos de tramo.

    Se ejecuta en segundo plano y recalcula periódicamente las frecuencias
    promedio de paso para todas las combinaciones estación-ruta, y el tiempo
    de cada tramo entre estaciones (la base del ETA).
    El intervalo entre cálculos y la ventana de tiempo de análisis se
    toman de la configuración (settings).

    El bucle:
        1. Espera el intervalo de cálculo (en segundos).
        2. Adquiere una conexión del pool.
        3. Llama a recalcular_frecuencias() con la ventana de análisis.
        4. Llama a recalcular_tiempos_tramo().
        5. Vuelve a esperar y repite.

    Esta función está  para ejecutarse como una tarea asíncrona
    y ser cancelada al detener la aplicación.
    """
    pool = await get_pool()

    # Convertir el intervalo de cálculo de minutos a segundos para asyncio.sleep()
    intervalo_calculo = settings.frecuencia_intervalo_calculo_minutos * 60

    # Ventana de tiempo hacia atrás (en minutos) que se usa para calcular el promedio
    intervalo_analisis = settings.frecuencia_intervalo_analisis_minutos

    # Log de inicio del worker con los parámetros configurados
    logger.info(
        "Worker de frecuencias iniciado. Calcula cada %d min sobre ventana de %d min.",
        settings.frecuencia_intervalo_calculo_minutos,
        intervalo_analisis,
    )

    while True:
        await asyncio.sleep(intervalo_calculo)
        try:
            # Adquirir una conexión del pool (contexto async with)
            async with pool.acquire() as conn:
                # Ejecutar el recálculo de frecuencias y tiempos de tramo
                await recalcular_frecuencias(conn, intervalo_analisis)
                await recalcular_tiempos_tramo(conn)

            logger.debug(
                "Frecuencias y tiempos de tramo recalculados (ventana: %d min).", intervalo_analisis
            )

        except Exception as e:
            logger.error("Error al recalcular frecuencias y tiempos de tramo: %s", e)

# API

def _resumir_estado(estado: EstadoWorker | None) -> dict:
    """
    Convierte el último ciclo guardado en el resumen que muestra /health.

    Se considera que el worker funciona (ok=True) si su último ciclo exitoso
    terminó hace menos de 3 intervalos de polling. Eso tolera un ciclo
    fallido aislado (p. ej. un timeout de SONDA), pero no dos seguidos.

    Args:
        estado: Último ciclo exitoso, o None si no hay ninguno.

    Returns:
        Diccionario con:
            - ok: True si el worker completó un ciclo recientemente.
            - ultimo_ciclo: Momento (UTC) en que terminó el último ciclo
              exitoso, o None si aún no hay ninguno.
            - vehiculos: Vehículos recibidos del feed en ese ciclo.
            - duracion_ciclo_segundos: Cuánto tardó ese ciclo.
    """
    if estado is None:
        return {"ok": False, "ultimo_ciclo": None, "vehiculos": 0, "duracion_ciclo_segundos": None}

    limite_segundos = 3 * settings.polling_interval_seconds
    antiguedad = (datetime.now(timezone.utc) - estado.ultimo_ciclo).total_seconds()
    return {
        "ok": antiguedad <= limite_segundos,
        "ultimo_ciclo": estado.ultimo_ciclo,
        "vehiculos": estado.vehiculos,
        "duracion_ciclo_segundos": round(estado.duracion_ciclo_segundos, 2),
    }


async def estado_polling() -> dict:
    """
    Resume la salud del worker de polling para el endpoint /health.

    Lee el último ciclo exitoso de la tabla estado_worker, así funciona
    aunque el worker corra en otro proceso que la API. Si la base de datos
    no responde, el worker se reporta como caído en lugar de lanzar error.

    Returns:
        El diccionario de _resumir_estado().
    """
    try:
        pool = await get_pool()
        async with pool.acquire() as conn:
            estado = await get_estado_worker(conn)
    except Exception as e:
        logger.warning("No se pudo leer el estado del worker: %s", e)
        estado = None
    return _resumir_estado(estado)


async def iniciar_worker() -> None:
    """
    Inicia el worker de polling y el de frecuencias como tareas asincronas en segundo plano.

    Esta función se llama desde app/worker_main.py al arrancar el proceso
    del worker.

    Las tareas se guardan en variables globales para poder cancelarlas
    al apagar.
    """
    global _worker_polling_task, _worker_frecuencias_task
    _worker_polling_task = asyncio.create_task(_loop_polling(), name="worker-polling")
    _worker_frecuencias_task = asyncio.create_task(_loop_frecuencias(), name="worker-frecuencias")


async def detener_worker() -> None:
    """
    Detiene el worker de polling y de frecuencias.

    Cancela la tarea asíncrona del worker y espera a que termine.

    Esta función se llama desde app/worker_main.py al apagar el proceso
    del worker, asegurando que no queden tareas colgadas.
    """
    global _worker_polling_task, _worker_frecuencias_task
    for task in (_worker_polling_task, _worker_frecuencias_task):
        if task and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
    _worker_polling_task = None
    _worker_frecuencias_task = None
    logger.info("Workers detenidos.")