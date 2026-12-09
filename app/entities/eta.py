"""
Entidades del ETA (tiempo estimado de llegada).

    - VehiculoHaciaEstacion: un autobús que todavía no llega a la estación,
      con lo que hace falta para estimar cuándo llegará (lo arma el repository).
    - ProximoVehiculo: el que llega primero de cada ruta (lo que ve el usuario).
"""

from pydantic import BaseModel


class VehiculoHaciaEstacion(BaseModel):
    """
    Autobús que va hacia una estación por una de sus rutas.

    Attributes:
        route_id: Ruta (un sentido de un servicio) que está recorriendo.
        vehicle_id: Identificador del vehículo.
        label: Número visible del autobús.
        estaciones_restantes: Estaciones que le faltan para llegar, contando
            la de destino.
        segundos_recorrido: Tiempo típico desde su última estación hasta la
            de destino (suma de los tiempos de tramo).
        segundos_desde_paso: Cuánto hace que pasó por su última estación.
        metros_recorrido: Distancia desde su última estación hasta la de
            destino, pasando por las estaciones intermedias.
        metros_avanzados: Distancia en línea recta entre su última estación
            y su posición GPS actual.
    """
    route_id: str
    vehicle_id: str
    label: str | None = None
    estaciones_restantes: int
    segundos_recorrido: float
    segundos_desde_paso: float
    metros_recorrido: float
    metros_avanzados: float


class ProximoVehiculo(BaseModel):
    """
    El próximo autobús de una ruta en llegar a una estación.

    Attributes:
        vehicle_id: Identificador del vehículo.
        label: Número visible del autobús.
        llega_en_minutos: Minutos estimados para que llegue. 0 significa que
            ya debería estar llegando.
        estaciones_restantes: Estaciones que le faltan, contando la de destino.

    Example:
        >>> ProximoVehiculo(vehicle_id="69475", label="1034",
        ...                 llega_en_minutos=4.5, estaciones_restantes=3)
    """
    vehicle_id: str
    label: str | None = None
    llega_en_minutos: float
    estaciones_restantes: int
