"""
Tests de la compresión gzip de las respuestas.

El frontend dibuja el mapa con los endpoints /mapa/*, que devuelven GeoJSON
de decenas a cientos de KB; con gzip bajan a 1/5-1/8 de su tamaño.

Se verifica que:
    - Las respuestas grandes llegan comprimidas si el cliente acepta gzip.
    - El contenido es el mismo con y sin compresión.
    - Si el cliente no acepta gzip, la respuesta va sin comprimir.
    - Las respuestas chicas (menos de 500 bytes) no se comprimen.
"""


async def _insertar_estaciones(conn, cantidad: int) -> None:
    """Inserta estaciones de prueba para que /mapa/estaciones pase de 500 bytes."""
    await conn.executemany(
        """
        INSERT INTO estaciones (stop_id, nombre, lat, lon, ubicacion)
        VALUES ($1, $2, $3, $4, ST_SetSRID(ST_MakePoint($4, $3), 4326)::geography)
        """,
        [
            (f"est{i:03}", f"Estación {i}", 19.40 + i * 0.001, -99.15 + i * 0.001)
            for i in range(cantidad)
        ],
    )


async def test_respuesta_grande_llega_comprimida(client, conn):
    """
    Con Accept-Encoding: gzip (lo que mandan los navegadores), el GeoJSON
    llega comprimido y con Vary, para que un caché no se lo sirva a un
    cliente que no acepta gzip.
    """
    await _insertar_estaciones(conn, 20)

    resp = await client.get("/mapa/estaciones", headers={"Accept-Encoding": "gzip"})

    assert resp.status_code == 200
    assert resp.headers["content-encoding"] == "gzip"
    assert "accept-encoding" in resp.headers["vary"].lower()
    # httpx descomprime solo: por la red viajaron menos bytes de los que se leen.
    assert resp.num_bytes_downloaded < len(resp.content)
    assert len(resp.json()["features"]) == 20


async def test_mismo_contenido_con_y_sin_compresion(client, conn):
    """Si el cliente no acepta gzip, recibe la respuesta sin comprimir y con los mismos datos."""
    await _insertar_estaciones(conn, 20)

    comprimida = await client.get("/mapa/estaciones", headers={"Accept-Encoding": "gzip"})
    sin_comprimir = await client.get("/mapa/estaciones", headers={"Accept-Encoding": "identity"})

    assert "content-encoding" not in sin_comprimir.headers
    assert comprimida.json() == sin_comprimir.json()


async def test_respuesta_chica_no_se_comprime(client):
    """
    La respuesta de / pesa menos de 500 bytes: comprimirla no ahorra nada.
    Este test también falla si GZipMiddleware queda por fuera del de
    slowapi, que reenvía las respuestas en partes y gzip las comprimiría
    todas sin importar su tamaño.
    """
    resp = await client.get("/", headers={"Accept-Encoding": "gzip"})

    assert resp.status_code == 200
    assert "content-encoding" not in resp.headers
