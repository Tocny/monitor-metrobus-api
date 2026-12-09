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
from app.repositories.tiempos_tramo_repository import calcular_y_guardar_tiempos_tramo

settings = get_settings()

TOPE_TRAMO_SEGUNDOS = 20 * 60
"""
Un par de pasos consecutivos más separado que esto no mide un tramo: es una
espera en terminal o un autobús que dejó de reportar. En los datos reales,
el 99% de los tramos tarda menos de 8 min (los exprés más largos, ~7 km,
quedan muy por debajo del tope).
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
