"""
Tests del ETA (próximo autobús por ruta).

Ruta de prueba: r001 = est001 (orden 1) -> est002 (2) -> est003 (3), con
tramos medidos de 300 s y 200 s. La estación de destino es est003.

Casos cubiertos:
    1. Se suman los tramos que faltan, se mide cuánto avanzó (tiempo y GPS)
       y se elige el autobús que llega primero.
    2. No cuentan: los que ya pasaron, los que no pasan por una estación
       hace mucho, los de posición vieja ni los que cambiaron de ruta.
    3. Un tramo nunca medido se estima con la distancia.
    4. Reglas de elegir_proximos(): un autobús detenido no llega "en 0 min",
       se toma la estimación mayor, una entrada por ruta.
"""

import pytest

from app.entities.eta import VehiculoHaciaEstacion
from app.repositories.tiempos_tramo_repository import get_vehiculos_hacia_estacion
from app.services.eta_service import VELOCIDAD_RESPALDO_KMH, elegir_proximos

VIGENCIA_MIN = 5
ANTIGUEDAD_PASO_MIN = 20
VELOCIDAD_MPS = VELOCIDAD_RESPALDO_KMH / 3.6

# Coordenadas de las estaciones de datos_base
EST001 = (19.4284, -99.1677)
EST002 = (19.3947, -99.1429)
EST003 = (19.4730, -99.1392)


def _entre(a, b, fraccion):
    """Punto a esa fracción del camino entre a y b (lat, lon)."""
    return (a[0] + (b[0] - a[0]) * fraccion, a[1] + (b[1] - a[1]) * fraccion)


@pytest.fixture
async def ruta_de_tres(conn, datos_base):
    """Agrega est003 al final de r001 y mide sus dos tramos."""
    await conn.execute(
        "INSERT INTO ruta_estaciones (route_id, stop_id, sentido, orden) VALUES ('r001', 'est003', 'IDA', 3)"
    )
    await conn.execute(
        """
        INSERT INTO tiempos_tramo (route_id, estacion_origen, estacion_destino, segundos, muestras, calculado_en)
        VALUES ('r001', 'est001', 'est002', 300, 5, NOW()),
               ('r001', 'est002', 'est003', 200, 5, NOW())
        """
    )


async def _vehiculo(conn, vehicle_id, posicion=EST001, route_id="r001", posicion_hace="30 seconds"):
    await conn.execute(
        """
        INSERT INTO vehiculos_actuales (vehicle_id, label, route_id, lat, lon, feed_timestamp)
        VALUES ($1, $1, $2, $3, $4, extract(epoch FROM NOW() - $5::text::interval)::int)
        """,
        vehicle_id, route_id, posicion[0], posicion[1], posicion_hace,
    )


async def _distancia(conn, a, b):
    return await conn.fetchval(
        "SELECT ST_Distance(x.ubicacion, y.ubicacion, false) FROM estaciones x, estaciones y WHERE x.stop_id = $1 AND y.stop_id = $2",
        a, b,
    )


async def _paso(conn, vehicle_id, estacion_id, hace, route_id="r001"):
    await conn.execute(
        """
        INSERT INTO pasos_registrados (estacion_id, route_id, vehicle_id, detectado_en)
        VALUES ($1, $2, $3, NOW() - $4::text::interval)
        """,
        estacion_id, route_id, vehicle_id, hace,
    )


async def _hacia_est003(conn):
    vehiculos = await get_vehiculos_hacia_estacion(
        conn, "est003", VIGENCIA_MIN, ANTIGUEDAD_PASO_MIN, VELOCIDAD_MPS
    )
    return {v.vehicle_id: v for v in vehiculos}


# Consulta (contra la base de datos)

async def test_suma_los_tramos_y_elige_el_que_llega_primero(conn, ruta_de_tres):
    # A pasó por est001 hace 2 min (de 300 + 200 s) y va al 40% del primer tramo.
    await _vehiculo(conn, "A", _entre(EST001, EST002, 0.4)); await _paso(conn, "A", "est001", "2 min")
    # B pasó por est002 hace 1 min (de 200 s) y va al 30% del tramo.
    await _vehiculo(conn, "B", _entre(EST002, EST003, 0.3)); await _paso(conn, "B", "est002", "1 min")
    d1, d2 = await _distancia(conn, "est001", "est002"), await _distancia(conn, "est002", "est003")

    vehiculos = await _hacia_est003(conn)

    a = vehiculos["A"]
    assert a.segundos_recorrido == pytest.approx(500)
    assert a.estaciones_restantes == 2
    assert a.segundos_desde_paso == pytest.approx(120)
    assert a.metros_recorrido == pytest.approx(d1 + d2)
    assert a.metros_avanzados == pytest.approx(0.4 * d1, rel=0.01)
    assert vehiculos["B"].segundos_recorrido == pytest.approx(200)

    proximo = elegir_proximos(list(vehiculos.values()))["r001"]
    assert proximo.vehicle_id == "B"
    assert proximo.llega_en_minutos == pytest.approx(2.3)  # (200 - 60) s
    assert proximo.estaciones_restantes == 1


async def test_descarta_los_que_no_van_hacia_la_estacion(conn, ruta_de_tres):
    # Ya pasó por la estación de destino.
    await _vehiculo(conn, "ya_paso"); await _paso(conn, "ya_paso", "est003", "1 min")
    # Su último paso fue hace 30 min: no se sabe por dónde va.
    await _vehiculo(conn, "perdido"); await _paso(conn, "perdido", "est001", "30 min")
    # Su posición ya no es vigente (dejó de reportar).
    await _vehiculo(conn, "sin_senal", posicion_hace="10 min"); await _paso(conn, "sin_senal", "est001", "2 min")
    # Ahora recorre otra ruta, aunque antes pasó por r001.
    await _vehiculo(conn, "cambio", route_id="r002"); await _paso(conn, "cambio", "est001", "2 min")
    # Su último paso fue en otra ruta: terminó el recorrido de r001.
    await _vehiculo(conn, "otra_ruta"); await _paso(conn, "otra_ruta", "est001", "5 min")
    await _paso(conn, "otra_ruta", "est002", "1 min", route_id="r002")

    assert await _hacia_est003(conn) == {}


async def test_tramo_sin_medir_se_estima_con_la_distancia(conn, ruta_de_tres):
    await conn.execute("DELETE FROM tiempos_tramo WHERE estacion_origen = 'est002'")
    await _vehiculo(conn, "B"); await _paso(conn, "B", "est002", "1 min")
    distancia = await conn.fetchval(
        """
        SELECT ST_Distance(a.ubicacion, b.ubicacion, false) FROM estaciones a, estaciones b
        WHERE a.stop_id = 'est002' AND b.stop_id = 'est003'
        """
    )

    vehiculos = await _hacia_est003(conn)

    assert vehiculos["B"].segundos_recorrido == pytest.approx(distancia / VELOCIDAD_MPS)


# elegir_proximos() (sin base de datos)

def _v(vehicle_id, recorrido, desde_paso, metros_avanzados=0.0, route_id="r001"):
    """Autobús a 1000 m de la estación de destino (contados desde su última estación)."""
    return VehiculoHaciaEstacion(
        route_id=route_id, vehicle_id=vehicle_id, estaciones_restantes=2,
        segundos_recorrido=recorrido, segundos_desde_paso=desde_paso,
        metros_recorrido=1000.0, metros_avanzados=metros_avanzados,
    )


def test_detenido_no_llega_en_cero():
    # Pasó por su estación hace 10 min (el recorrido típico es de 5), pero
    # solo se ha movido 100 de 1000 m: le falta el 90% del recorrido.
    # Con datos reales, estos autobuses aparecían "llegando" y le ganaban
    # al que de verdad venía en camino.
    detenido = _v("detenido", 300, 600, metros_avanzados=100)
    en_camino = _v("en_camino", 300, 120, metros_avanzados=500)

    proximos = elegir_proximos([detenido, en_camino])

    assert proximos["r001"].vehicle_id == "en_camino"
    assert elegir_proximos([detenido])["r001"].llega_en_minutos == 4.5


def test_toma_la_estimacion_mayor():
    # Por tiempo le faltan 300 - 120 = 180 s; por posición (50%), 150 s.
    assert elegir_proximos([_v("x", 300, 120, metros_avanzados=500)])["r001"].llega_en_minutos == 3.0


def test_ya_llegando_queda_en_cero_y_no_negativo():
    proximo = elegir_proximos([_v("llegando", 300, 400, metros_avanzados=1000)])["r001"]

    assert proximo.llega_en_minutos == 0.0


def test_un_proximo_por_ruta():
    proximos = elegir_proximos([
        _v("lejos", 900, 0),
        _v("cerca", 300, 0),
        _v("otra", 600, 0, route_id="r002"),
    ])

    assert proximos["r001"].vehicle_id == "cerca"
    assert proximos["r002"].vehicle_id == "otra"
    assert elegir_proximos([]) == {}


# Endpoint

async def test_estado_de_la_estacion_incluye_el_proximo(client, conn, ruta_de_tres):
    # A pasó por est001 hace 2 min y va a la mitad del tramo hacia est002
    # (orden 2 en r001): le faltan 300 - 120 s.
    await _vehiculo(conn, "A", _entre(EST001, EST002, 0.5)); await _paso(conn, "A", "est001", "2 min")

    resp = await client.get("/estaciones/est002/estado")

    assert resp.status_code == 200
    rutas = {r["route_id"]: r for r in resp.json()["rutas"]}
    assert rutas["r001"]["proximo"] == {
        "vehicle_id": "A",
        "label": "A",
        "llega_en_minutos": 3.0,
        "estaciones_restantes": 1,
    }
    # En r002, est002 es la primera estación: nadie viene antes.
    assert rutas["r002"]["proximo"] is None
