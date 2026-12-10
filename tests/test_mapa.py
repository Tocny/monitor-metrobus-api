"""
Tests de los endpoints del mapa (/mapa/*).

Se verifica que:
    - Las coordenadas de estaciones, vehículos y rutas van redondeadas a
      7 decimales (~1 cm), no con los ~14 que traen el GTFS y el feed.
"""

import time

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
