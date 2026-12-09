"""
Repository de tiempos de tramo.

Acceso a la tabla `tiempos_tramo`: cuánto tarda un autobús de una estación
a la siguiente de su ruta. Es la base del cálculo del ETA.

Dependencias:
    - asyncpg
"""

import asyncpg

# Consultas SQL

_SQL_CALCULAR_TIEMPOS_TRAMO = """
    WITH transiciones AS (
        SELECT
            pr.route_id,
            LAG(pr.estacion_id) OVER w                   AS estacion_origen,
            pr.estacion_id                               AS estacion_destino,
            re.orden - LAG(re.orden) OVER w              AS salto,
            EXTRACT(EPOCH FROM pr.detectado_en - LAG(pr.detectado_en) OVER w) AS segundos
        FROM pasos_registrados pr
        JOIN ruta_estaciones re
          ON re.route_id = pr.route_id AND re.stop_id = pr.estacion_id
        WHERE pr.detectado_en > NOW() - make_interval(mins => $1::int)
        WINDOW w AS (PARTITION BY pr.vehicle_id, pr.route_id ORDER BY pr.detectado_en)
    )
    INSERT INTO tiempos_tramo
        (route_id, estacion_origen, estacion_destino, segundos, muestras, calculado_en)
    SELECT
        route_id,
        estacion_origen,
        estacion_destino,
        percentile_cont(0.5) WITHIN GROUP (ORDER BY segundos),
        count(*),
        NOW()
    FROM transiciones
    WHERE salto = 1 AND segundos > 0 AND segundos <= $2
    GROUP BY route_id, estacion_origen, estacion_destino
    ON CONFLICT (route_id, estacion_origen) DO UPDATE SET
        estacion_destino = EXCLUDED.estacion_destino,
        segundos         = EXCLUDED.segundos,
        muestras         = EXCLUDED.muestras,
        calculado_en     = EXCLUDED.calculado_en
"""
# Mide cada tramo con los pasos de los últimos $1 minutos:
#   1. Ordena los pasos de cada autobús en cada ruta por tiempo (ventana w)
#      y empareja cada paso con el anterior del mismo autobús.
#   2. Se queda con los pares de estaciones consecutivas (salto = 1).
#      Si el autobús se saltó una estación sin que se detectara, el par no
#      mide un tramo y se descarta (en datos reales es ~9% de los pares).
#   3. Descarta pares de más de $2 segundos: son esperas en terminal o
#      autobuses que dejaron de reportar, no el tiempo normal del tramo.
#   4. Guarda la mediana (no el promedio, para que un atorón aislado no la
#      mueva) y cuántas muestras tuvo.
# Los tramos sin pasos en la ventana no se tocan: conservan su último valor.


# Funciones

async def calcular_y_guardar_tiempos_tramo(
    conn: asyncpg.Connection,
    ventana_minutos: int,
    tope_segundos: int,
) -> None:
    """
    Recalcula el tiempo típico de cada tramo con los pasos recientes.

    Args:
        conn: Conexión activa a PostgreSQL.
        ventana_minutos: Minutos de pasos hacia atrás que se usan.
        tope_segundos: Pares de pasos más separados que esto se descartan.
    """
    await conn.execute(_SQL_CALCULAR_TIEMPOS_TRAMO, ventana_minutos, tope_segundos)
