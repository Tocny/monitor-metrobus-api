"""
Entidad del estado del worker de polling.

El worker corre en su propio proceso, así que su estado se guarda en la
tabla `estado_worker` para que /health (en el proceso de la API) lo lea.
"""

from datetime import datetime

from pydantic import BaseModel


class EstadoWorker(BaseModel):
    """
    Resultado del último ciclo de polling que terminó bien.

    Attributes:
        ultimo_ciclo: Momento (UTC) en que terminó el ciclo.
        vehiculos: Vehículos que traía el feed en ese ciclo.
        duracion_ciclo_segundos: Cuánto tardó el ciclo.
    """
    ultimo_ciclo: datetime
    vehiculos: int
    duracion_ciclo_segundos: float
