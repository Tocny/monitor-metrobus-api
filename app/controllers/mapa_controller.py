"""
Controller: datos geográficos para el mapa.

Proporciona endpoints que devuelven datos geoespaciales en formato GeoJSON

Permite obtener:
    - todas las estaciones como puntos.
    - la posición actual de todos los vehículos como puntos.
    - los trazados de todas las rutas como líneas.

Las coordenadas van redondeadas a PRECISION_COORDENADAS decimales.

Las estaciones y las rutas solo cambian al recargar el GTFS: se guardan en
memoria ya serializadas y se mandan con ETag (ver _respuesta_cacheada). Los
vehículos cambian cada 30 s y se consultan siempre.

Dependencias:
    - FastAPI
    - asyncpg
    - app.services.mapa_service
"""

import hashlib
import json
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone

import asyncpg
from fastapi import APIRouter, Depends, Request, Response

from app.db.session import get_db
from app.services.mapa_service import (
    obtener_estaciones_para_mapa,
    obtener_rutas_para_mapa,
    obtener_vehiculos_para_mapa,
)

# Router con prefijo "/mapa"
router = APIRouter(prefix="/mapa", tags=["mapa"])

PRECISION_COORDENADAS = 7
"""
Decimales de las coordenadas del GeoJSON. 7 decimales son ~1 cm: no se nota
ni con el zoom máximo de MapLibre (22, donde 1 pixel mide ~1.8 cm en la
CDMX). El GTFS trae ~14 decimales (precisión de nanómetros, que es ruido del
punto flotante) y con ellos las rutas pesaban el doble.
"""


def _punto(lon: float, lat: float) -> list[float]:
    """Par [lon, lat] de GeoJSON, redondeado a PRECISION_COORDENADAS."""
    return [round(lon, PRECISION_COORDENADAS), round(lat, PRECISION_COORDENADAS)]


def _hora_utc(timestamp_unix: int) -> str:
    """
    Timestamp UNIX → ISO 8601 en UTC ("2026-12-10T04:21:12+00:00"), el mismo
    formato con el que salen las demás horas de la API (detectado_en de los
    pasos, ultimo_ciclo de /health).
    """
    return datetime.fromtimestamp(timestamp_unix, tz=timezone.utc).isoformat()


TTL_CACHE_SEGUNDOS = 10 * 60
"""
Cada cuánto se vuelve a armar el GeoJSON de estaciones y rutas. Armar el de
las rutas tarda ~0.4 s y antes se hacía en cada petición. Tras recargar el
GTFS, la API tarda a lo más esto en servir los datos nuevos (o se reinicia).
"""

_cache: dict[str, tuple[float, bytes, str]] = {}
"""GeoJSON ya serializado de cada endpoint: clave → (armado_en, cuerpo, etag)."""


def limpiar_cache() -> None:
    """Vacía el caché de estaciones y rutas (los tests lo hacen entre casos)."""
    _cache.clear()


async def _respuesta_cacheada(
    request: Request, clave: str, armar: Callable[[], Awaitable[dict]]
) -> Response:
    """
    Responde el GeoJSON de `clave` desde memoria. Lo arma con `armar()` si
    no está o si tiene TTL_CACHE_SEGUNDOS o más.

    Va con ETag y `Cache-Control: no-cache`: el navegador guarda la respuesta
    y la siguiente vez pregunta si cambió (If-None-Match). Si no cambió, se
    responde 304 sin cuerpo en lugar de mandar todo otra vez. El ETag sale
    del contenido, así que sigue valiendo tras reiniciar la API, y es débil
    (W/) porque gzip cambia los bytes pero no el contenido.
    """
    entrada = _cache.get(clave)
    if entrada is None or time.monotonic() - entrada[0] >= TTL_CACHE_SEGUNDOS:
        cuerpo = json.dumps(await armar(), ensure_ascii=False, separators=(",", ":")).encode()
        etag = f'W/"{hashlib.sha256(cuerpo).hexdigest()[:32]}"'
        entrada = _cache[clave] = (time.monotonic(), cuerpo, etag)
    _, cuerpo, etag = entrada

    headers = {"ETag": etag, "Cache-Control": "no-cache"}
    enviados = request.headers.get("if-none-match", "").split(",")
    if etag.removeprefix("W/") in (e.strip().removeprefix("W/") for e in enviados):
        return Response(status_code=304, headers=headers)
    return Response(cuerpo, media_type="application/json", headers=headers)


@router.get("/estaciones")
async def mapa_estaciones(request: Request, conn: asyncpg.Connection = Depends(get_db)):
    """
    Obtiene todas las estaciones de Metrobús como un
    GeoJSON FeatureCollection de puntos.

    Cada feature representa una estación con su geometría (Point) y
    propiedades. Los puntos se pueden dibujar en el mapa. Se sirve
    desde memoria con ETag (ver _respuesta_cacheada).

    route_ids son las rutas que paran en la estación según el GTFS; con
    ellas y /mapa/rutas el frontend puede filtrar o colorear las
    estaciones por línea sin pedir el estado de cada una.

    Args:
        request: Petición HTTP (para leer If-None-Match).
        conn: Conexión a la base de datos.

    Example:
        GET /mapa/estaciones
        Response:
        {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "geometry": {
                        "type": "Point",
                        "coordinates": [-99.140939, 19.467312]
                    },
                    "properties": {
                        "stop_id": "fa077f",
                        "nombre": "Potrero",
                        "route_ids": ["19492", "19494", "19499", "19997", "20295"]
                    }
                },
                ...
            ]
        }
    """
    async def armar() -> dict:
        estaciones = await obtener_estaciones_para_mapa(conn)
        features = [
            {
                "type": "Feature",
                "geometry": {
                    "type": "Point",
                    "coordinates": _punto(e.lon, e.lat),
                },
                "properties": {
                    "stop_id": e.stop_id,
                    "nombre": e.nombre,
                    "route_ids": e.route_ids,
                },
            }
            for e in estaciones
        ]
        return {"type": "FeatureCollection", "features": features}

    return await _respuesta_cacheada(request, "estaciones", armar)


@router.get("/vehiculos")
async def mapa_vehiculos(conn: asyncpg.Connection = Depends(get_db)):
    """
    Obtiene la posición actual de todos los vehículos activos como un
    GeoJSON FeatureCollection de puntos.

    Este endpoint se actualiza cada 30 segundos (frecuencia del worker
    de polling).

    Cada feature representa un vehículo con su geometría y propiedades relevantes.
    `reportado_en` es la hora (UTC) en que el autobús reportó esa posición:
    sirve para mostrar hace cuánto se actualizó o atenuar los de señal vieja.

    Args:
        conn: Conexión a la base de datos.

    Example:
        GET /mapa/vehiculos
        Response:
        {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "geometry": {
                        "type": "Point",
                        "coordinates": [-99.140939, 19.467312]
                    },
                    "properties": {
                        "vehicle_id": "69379",
                        "label": "1203",
                        "route_id": "19429",
                        "velocidad": 12.5,
                        "estacion_actual_id": "fa077f",
                        "reportado_en": "2026-12-10T04:21:12+00:00"
                    }
                },
                ...
            ]
        }
    """
    vehiculos = await obtener_vehiculos_para_mapa(conn)
    features = [
        {
            "type": "Feature",
            "geometry": {
                "type": "Point",
                "coordinates": _punto(v.lon, v.lat),
            },
            "properties": {
                "vehicle_id": v.vehicle_id,
                "label": v.label,
                "route_id": v.route_id,
                "velocidad": v.velocidad,
                "estacion_actual_id": v.estacion_actual_id,
                "reportado_en": _hora_utc(v.feed_timestamp),
            },
        }
        for v in vehiculos
    ]
    return {"type": "FeatureCollection", "features": features}


@router.get("/rutas")
async def mapa_rutas(request: Request, conn: asyncpg.Connection = Depends(get_db)):
    """
    Obtiene los trazados geométricos de todas las rutas como un GeoJSON
    FeatureCollection de LineStrings.

    Cada feature representa una ruta completa con su geometría y propiedades.
    Los puntos de cada ruta se obtienen de la tabla shapes y se ordenan
    para formar la línea continua. Se sirve desde memoria con ETag (ver
    _respuesta_cacheada).

    Args:
        request: Petición HTTP (para leer If-None-Match).
        conn: Conexión a la base de datos.

    Example:
        GET /mapa/rutas
        Response:
        {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "geometry": {
                        "type": "LineString",
                        "coordinates": [
                            [-99.140939, 19.467312],
                            [-99.140775, 19.467537],
                            ...
                        ]
                    },
                    "properties": {
                        "route_id": "19429",
                        "nombre_corto": "3",
                        "nombre_largo": "L03d03-1 tenayuca - la raza",
                        "color": "#7A9A01"
                    }
                },
                ...
            ]
        }
    """
    async def armar() -> dict:
        rutas, shapes = await obtener_rutas_para_mapa(conn)
        rutas_dict = {r.route_id: r for r in rutas}

        features = [
            {
                "type": "Feature",
                "geometry": {
                    "type": "LineString",
                    "coordinates": [_punto(p.lon, p.lat) for p in puntos],
                },
                "properties": {
                    "route_id": route_id,
                    "nombre_corto": rutas_dict[route_id].nombre_corto if route_id in rutas_dict else None,
                    "nombre_largo": rutas_dict[route_id].nombre_largo if route_id in rutas_dict else None,
                    "color": f"#{rutas_dict[route_id].color}" if route_id in rutas_dict and rutas_dict[route_id].color else "#000000",
                },
            }
            for route_id, puntos in shapes.items()
        ]
        return {"type": "FeatureCollection", "features": features}

    return await _respuesta_cacheada(request, "rutas", armar)