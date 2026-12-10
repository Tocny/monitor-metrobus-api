"""
Tests de los endpoints del mapa (/mapa/*).

Se verifica que:
    - Las coordenadas de estaciones, vehículos y rutas van redondeadas a
      7 decimales (~1 cm), no con los ~14 que traen el GTFS y el feed.
    - Estaciones y rutas llevan ETag: si el navegador manda el que tiene,
      se responde 304 sin cuerpo.
    - Se sirven desde memoria hasta que vence TTL_CACHE_SEGUNDOS; al
      vencer reflejan los cambios de la BD, con otro ETag.
    - Cada estación trae las rutas que paran en ella (route_ids).
    - Los vehículos no se cachean.
    - Cada vehículo trae la hora de su posición (reportado_en) en UTC.
"""

import time
from datetime import datetime, timezone

from app.controllers import mapa_controller

# Coordenadas con más decimales de los que se mandan, y cómo deben quedar.
LAT, LON = 19.428412345678912, -99.167712345678912
LAT_7, LON_7 = 19.4284123, -99.1677123


async def test_coordenadas_redondeadas_a_7_decimales(client, conn):
    await conn.execute(
        """
        INSERT INTO estaciones (stop_id, nombre, lat, lon, ubicacion)
        VALUES ('est001', 'Insurgentes', $1, $2, ST_SetSRID(ST_MakePoint($2, $1), 4326)::geography)
        """,
        LAT, LON,
    )
    await conn.execute(
        "INSERT INTO rutas (route_id, nombre_corto, nombre_largo, color) VALUES ('r001', '1', 'Línea 1', 'D40D0D')"
    )
    await conn.execute(
        "INSERT INTO shapes (route_id, secuencia, lat, lon) VALUES ('r001', 1, $1, $2), ('r001', 2, $1, $2)",
        LAT, LON,
    )
    await conn.execute(
        """
        INSERT INTO vehiculos_actuales (vehicle_id, label, route_id, lat, lon, feed_timestamp)
        VALUES ('v001', '100', 'r001', $1, $2, $3)
        """,
        LAT, LON, int(time.time()),
    )

    estaciones = (await client.get("/mapa/estaciones")).json()["features"]
    vehiculos = (await client.get("/mapa/vehiculos")).json()["features"]
    rutas = (await client.get("/mapa/rutas")).json()["features"]

    assert estaciones[0]["geometry"]["coordinates"] == [LON_7, LAT_7]
    assert vehiculos[0]["geometry"]["coordinates"] == [LON_7, LAT_7]
    assert rutas[0]["geometry"]["coordinates"] == [[LON_7, LAT_7], [LON_7, LAT_7]]


async def test_estaciones_traen_sus_rutas(client, conn, datos_base):
    """route_ids: cada ruta una vez y ordenadas; lista vacía si no para ninguna."""
    await conn.execute(
        """
        INSERT INTO estaciones (stop_id, nombre, lat, lon, ubicacion)
        VALUES ('est004', 'Sin rutas', 19.40, -99.15, ST_SetSRID(ST_MakePoint(-99.15, 19.40), 4326)::geography)
        """
    )
    # est003 se inserta con r002 antes que r001, y r001 pasa por ella en
    # los dos sentidos: debe salir una sola vez y en orden.
    await conn.executemany(
        "INSERT INTO ruta_estaciones (route_id, stop_id, sentido, orden) VALUES ($1, $2, $3, $4)",
        [("r002", "est003", "IDA", 3), ("r001", "est003", "IDA", 3), ("r001", "est003", "REGRESO", 4)],
    )

    estaciones = (await client.get("/mapa/estaciones")).json()["features"]
    rutas = {f["properties"]["stop_id"]: f["properties"]["route_ids"] for f in estaciones}

    assert rutas == {
        "est001": ["r001", "r002"],
        "est002": ["r001", "r002"],
        "est003": ["r001", "r002"],
        "est004": [],
    }


async def test_estaciones_y_rutas_llevan_etag(client, datos_base):
    """Con ETag y no-cache, el navegador guarda la respuesta y pregunta si cambió antes de usarla."""
    for endpoint in ("/mapa/estaciones", "/mapa/rutas"):
        resp = await client.get(endpoint)

        assert resp.status_code == 200
        assert resp.headers["etag"].startswith('W/"')
        assert resp.headers["cache-control"] == "no-cache"


async def test_responde_304_si_el_navegador_ya_lo_tiene(client, datos_base):
    primera = await client.get("/mapa/estaciones")

    resp = await client.get("/mapa/estaciones", headers={"If-None-Match": primera.headers["etag"]})

    assert resp.status_code == 304
    assert resp.content == b""
    assert resp.headers["etag"] == primera.headers["etag"]


async def test_cambios_en_la_bd_se_ven_al_vencer_el_cache(client, conn, datos_base, monkeypatch):
    """
    Escenario: se recarga el GTFS y una estación cambia de nombre. Mientras
    no vence el caché se sigue sirviendo la versión guardada; al vencer, sale
    la nueva con otro ETag, así que el navegador que tenía la vieja la descarga.
    """
    antes = await client.get("/mapa/estaciones")
    await conn.execute("UPDATE estaciones SET nombre = 'Insurgentes Sur' WHERE stop_id = 'est001'")

    cacheada = await client.get("/mapa/estaciones")
    assert cacheada.json() == antes.json()

    monkeypatch.setattr(mapa_controller, "TTL_CACHE_SEGUNDOS", 0)
    nueva = await client.get("/mapa/estaciones", headers={"If-None-Match": antes.headers["etag"]})

    assert nueva.status_code == 200
    assert nueva.headers["etag"] != antes.headers["etag"]
    assert "Insurgentes Sur" in [f["properties"]["nombre"] for f in nueva.json()["features"]]


async def test_vehiculos_no_se_cachean(client, conn):
    """Los vehículos cambian cada 30 s: cada petición consulta la BD."""
    primera = await client.get("/mapa/vehiculos")
    await conn.execute(
        """
        INSERT INTO vehiculos_actuales (vehicle_id, label, route_id, lat, lon, feed_timestamp)
        VALUES ('v001', '100', 'r001', 19.4284, -99.1677, $1)
        """,
        int(time.time()),
    )

    segunda = await client.get("/mapa/vehiculos")

    assert "etag" not in segunda.headers
    assert len(primera.json()["features"]) == 0
    assert len(segunda.json()["features"]) == 1


async def test_vehiculo_trae_la_hora_de_su_posicion(client, conn, datos_base):
    """
    reportado_en es el timestamp del feed (cuándo reportó el autobús esa
    posición) en ISO 8601 UTC, con el mismo formato que detectado_en: si un
    paso y una posición son del mismo instante, las dos horas son el mismo texto.
    """
    hace_40_s = int(time.time()) - 40
    await conn.execute(
        """
        INSERT INTO vehiculos_actuales (vehicle_id, label, route_id, lat, lon, feed_timestamp)
        VALUES ('v001', '100', 'r001', 19.4284, -99.1677, $1)
        """,
        hace_40_s,
    )
    await conn.execute(
        """
        INSERT INTO pasos_registrados (estacion_id, route_id, vehicle_id, label, detectado_en)
        VALUES ('est001', 'r001', 'v001', '100', to_timestamp($1))
        """,
        hace_40_s,
    )

    vehiculos = await client.get("/mapa/vehiculos")
    paso = await client.get("/estaciones/est001/ultimo-paso?route_id=r001")

    reportado_en = vehiculos.json()["features"][0]["properties"]["reportado_en"]
    assert datetime.fromisoformat(reportado_en) == datetime.fromtimestamp(hace_40_s, tz=timezone.utc)
    assert reportado_en == paso.json()["detectado_en"]
