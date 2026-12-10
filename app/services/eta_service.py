"""
Service: ETA (tiempo estimado de llegada del próximo autobús).

El ETA se arma con los tiempos de tramo: cuánto tarda un autobús de cada
estación a la siguiente de su ruta, medido con los pasos recientes. Para
saber cuándo llega un autobús a una estación se suman los tramos que le
faltan desde la última estación por la que pasó.

Dependencias:
    - app.repositories.tiempos_tramo_repository
    - app.core.config
"""

import asyncpg

from app.core.config import get_settings
from app.entities.eta import ProximoVehiculo, VehiculoHaciaEstacion
from app.repositories.tiempos_tramo_repository import (
    calcular_y_guardar_tiempos_tramo,
    get_vehiculos_hacia_estacion,
)

settings = get_settings()

TOPE_TRAMO_SEGUNDOS = 20 * 60
"""
Un par de pasos consecutivos más separado que esto no mide un tramo: es una
espera en terminal o un autobús que dejó de reportar. En los datos reales,
el 99% de los tramos tarda menos de 8 min (los exprés más largos, ~7 km,
quedan muy por debajo del tope).

También es la antigüedad máxima del último paso de un autobús para darle
ETA: si lleva más que esto sin pasar por ninguna estación, no se sabe por
dónde va.
"""

VELOCIDAD_RESPALDO_KMH = 15
"""
Velocidad para estimar los tramos que nunca se han medido. Es la mediana
de los tramos medidos con pasos reales (15.4 km/h, incluye el tiempo
detenido en cada estación).
"""


async def recalcular_tiempos_tramo(conn: asyncpg.Connection) -> None:
    """
    Recalcula los tiempos de tramo con los pasos de los últimos
    eta_ventana_minutos. Lo llama el worker periódicamente.

    Args:
        conn: Conexión activa a PostgreSQL.
    """
    await calcular_y_guardar_tiempos_tramo(
        conn, settings.eta_ventana_minutos, TOPE_TRAMO_SEGUNDOS
    )


def elegir_proximos(vehiculos: list[VehiculoHaciaEstacion]) -> dict[str, ProximoVehiculo]:
    """
    Elige, por cada ruta, el autobús que llega primero y estima en cuánto.

    El tiempo restante se estima de dos formas y se toma la mayor:
        - Por tiempo: el recorrido típico desde su última estación menos lo
          que ya lleva desde que pasó por ella.
        - Por posición: el recorrido típico multiplicado por la fracción de
          distancia que le falta según su GPS.
    Para un autobús que avanza normalmente ambas coinciden. Para uno detenido
    (tráfico, terminal, fuera de servicio), la primera llega a 0 aunque no se
    haya movido; con la segunda, el ETA refleja lo que de verdad le falta y
    no le gana a otro que sí viene en camino. La distancia en línea recta
    puede quedarse corta en curvas, lo que solo vuelve la estimación por
    posición un poco más conservadora.

    Args:
        vehiculos: Autobuses en camino (ver get_vehiculos_hacia_estacion()).

    Returns:
        Diccionario route_id -> ProximoVehiculo. Las rutas sin autobuses en
        camino no aparecen.
    """
    mejores: dict[str, tuple[float, VehiculoHaciaEstacion]] = {}
    for v in vehiculos:
        avance = min(v.metros_avanzados / v.metros_recorrido, 1.0) if v.metros_recorrido > 0 else 0.0
        por_tiempo = v.segundos_recorrido - v.segundos_desde_paso
        por_posicion = v.segundos_recorrido * (1 - avance)
        restante = max(por_tiempo, por_posicion, 0.0)
        if v.route_id not in mejores or restante < mejores[v.route_id][0]:
            mejores[v.route_id] = (restante, v)

    return {
        route_id: ProximoVehiculo(
            vehicle_id=v.vehicle_id,
            label=v.label,
            llega_en_minutos=round(restante / 60, 1),
            estaciones_restantes=v.estaciones_restantes,
        )
        for route_id, (restante, v) in mejores.items()
    }


async def calcular_proximos(conn: asyncpg.Connection, stop_id: str) -> dict[str, ProximoVehiculo]:
    """
    El próximo autobús de cada ruta que pasa por una estación.

    Args:
        conn: Conexión activa a PostgreSQL.
        stop_id: Estación.

    Returns:
        Diccionario route_id -> ProximoVehiculo (ver elegir_proximos()).
    """
    vehiculos = await get_vehiculos_hacia_estacion(
        conn,
        stop_id,
        settings.vehiculo_vigencia_minutos,
        TOPE_TRAMO_SEGUNDOS // 60,
        VELOCIDAD_RESPALDO_KMH / 3.6,
    )
    return elegir_proximos(vehiculos)
