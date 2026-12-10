"""
Service: Mapa.

Capa intermedia entre el controller y los repositories para preparar
los datos necesarios para el mapa (estaciones, vehículos, rutas y
sus trazos).

Obtiene:
    - estaciones para mostrar en el mapa.
    - vehículos en tiempo real (última posición conocida).
    - rutas con sus shapes (trazos geométricos) para dibujar las líneas en el mapa.
→ Service (este módulo) → Repositories (acceso a datos)

Dependencias:
    - asyncpg 
    - app.repositories.* 
    - app.entities.*
"""

import asyncpg

from app.entities.estacion import EstacionEnMapa
from app.entities.ruta import Ruta
from app.entities.shape import ShapePunto
from app.entities.vehiculo import VehiculoActual
from app.repositories.estaciones_repository import get_estacion_cercana
from app.repositories.rutas_repository import get_todas_las_rutas
from app.repositories.shapes_repository import get_todos_los_puntos
from app.repositories.vehiculos_repository import get_vehiculos_recientes
from app.core.config import get_settings

settings = get_settings()


async def obtener_estaciones_para_mapa(
    conn: asyncpg.Connection,
) -> list[EstacionEnMapa]:
    """
    Obtiene todas las estaciones disponibles para mostrar en el mapa.

    Esta función consulta directamente la tabla estaciones y devuelve
    todas las estaciones con sus coordenadas y las rutas que pasan por
    cada una (ruta_estaciones). Es utilizada por el endpoint de mapa para
    dibujar los marcadores de estaciones.

    Van ordenadas por stop_id para que la respuesta salga idéntica cada vez
    que se arma y su ETag no cambie si los datos no cambiaron.

    Args:
        conn: Conexión activa a PostgreSQL.

    Returns:
        Lista de objetos EstacionEnMapa.

    Example:
        >>> estaciones = await obtener_estaciones_para_mapa(conn)
        >>> for e in estaciones[:3]:
        ...     print(f"{e.nombre}: ({e.lat}, {e.lon})")
        'Potrero: (19.476608, -132.652085)'
        'Circuito L1: (19.462622, -143.867237)'
        'San Simón: (19.459519, -146.438168)'
    """
    filas = await conn.fetch(
        """
        SELECT e.stop_id, e.nombre, e.lat, e.lon,
               COALESCE(
                   array_agg(DISTINCT re.route_id ORDER BY re.route_id)
                       FILTER (WHERE re.route_id IS NOT NULL),
                   '{}'
               ) AS route_ids
        FROM estaciones e
        LEFT JOIN ruta_estaciones re ON re.stop_id = e.stop_id
        GROUP BY e.stop_id
        ORDER BY e.stop_id
        """
    )
    return [EstacionEnMapa(**dict(f)) for f in filas]


async def obtener_vehiculos_para_mapa(
    conn: asyncpg.Connection,
) -> list[VehiculoActual]:
    """
    Obtiene la última posición conocida de los vehículos en servicio.

    Esta función delega en el repositorio de vehículos y solo devuelve
    los que reportaron en los últimos `vehiculo_vigencia_minutos`
    (configuración), para no mostrar autobuses que ya terminaron servicio.

    Args:
        conn: Conexión activa a PostgreSQL.

    Returns:
        Lista de objetos VehiculoActual con la última posición conocida
        de cada vehículo con señal reciente.

    Example:
        >>> vehiculos = await obtener_vehiculos_para_mapa(conn)
        >>> for v in vehiculos[:3]:
        ...     print(f"Autobús {v.label}: ({v.lat}, {v.lon})")
        'Autobús 1203: (19.467312, -99.140939)'
        'Autobús 1204: (19.467537, -99.140775)'
        'Autobús 1205: (19.467686, -99.140616)'
    """
    return await get_vehiculos_recientes(conn, settings.vehiculo_vigencia_minutos)


async def obtener_rutas_para_mapa(
    conn: asyncpg.Connection,
) -> tuple[list[Ruta], dict[str, list[ShapePunto]]]:
    """
    Obtiene todas las rutas y sus shapes.

    Esta función combina dos consultas en una sola operación para que
    el controller pueda construir el GeoJSON completo de todas las
    líneas, sin necesidad de hacer múltiples llamadas al repositorio.

    La estructura de retorno es:
        - Una lista de Rutas
        - Un diccionario donde cada clave es un route_id y el valor
          es la lista de puntos que forman su trazado

    Args:
        conn: Conexión activa a PostgreSQL.

    Returns:
        Tupla con:
            - Lista de objetos Ruta.
            - Diccionario {route_id: [ShapePunto, ...]} 
              con los puntos de cada ruta.

    Example:
        >>> rutas, shapes = await obtener_rutas_para_mapa(conn)
        >>> for ruta in rutas[:3]:
        ...     puntos = shapes.get(ruta.route_id, [])
        ...     print(f"Ruta {ruta.nombre_corto}: {len(puntos)} puntos")
        'Ruta 1: 234 puntos'
        'Ruta 2: 189 puntos'
        'Ruta 3: 156 puntos'
    """
    rutas = await get_todas_las_rutas(conn)
    shapes = await get_todos_los_puntos(conn)
    return rutas, shapes