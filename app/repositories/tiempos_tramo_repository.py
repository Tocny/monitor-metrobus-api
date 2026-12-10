"""
Repository de tiempos de tramo.

Acceso a la tabla `tiempos_tramo`: cuánto tarda un autobús de una estación
a la siguiente de su ruta. Es la base del cálculo del ETA.

Dependencias:
    - asyncpg
    - app.entities.eta.VehiculoHaciaEstacion
"""

import asyncpg

from app.entities.eta import VehiculoHaciaEstacion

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

_SQL_VEHICULOS_HACIA_ESTACION = """
    WITH destino AS (
        SELECT route_id, orden AS orden_destino
        FROM ruta_estaciones
        WHERE stop_id = $1
    ),
    candidatos AS MATERIALIZED (
        SELECT v.vehicle_id, v.label, v.route_id, v.lat, v.lon, d.orden_destino
        FROM vehiculos_actuales v
        JOIN destino d ON d.route_id = v.route_id
        WHERE to_timestamp(v.feed_timestamp) >= NOW() - make_interval(mins => $2::int)
    ),
    en_camino AS MATERIALIZED (
        SELECT
            c.vehicle_id, c.label, c.route_id, c.orden_destino,
            up.detectado_en,
            re.orden AS orden_origen,
            ST_Distance(
                e.ubicacion,
                ST_SetSRID(ST_MakePoint(c.lon, c.lat), 4326)::geography,
                false
            ) AS metros_avanzados
        FROM candidatos c
        CROSS JOIN LATERAL (
            SELECT route_id, estacion_id, detectado_en
            FROM pasos_registrados
            WHERE vehicle_id = c.vehicle_id
            ORDER BY detectado_en DESC
            LIMIT 1
        ) up
        JOIN ruta_estaciones re
          ON re.route_id = up.route_id AND re.stop_id = up.estacion_id
        JOIN estaciones e ON e.stop_id = up.estacion_id
        WHERE up.route_id = c.route_id
          AND up.detectado_en >= NOW() - make_interval(mins => $3::int)
          AND re.orden < c.orden_destino
    ),
    tramos AS MATERIALIZED (
        SELECT
            re.route_id,
            re.orden,
            tt.segundos AS segundos_medidos,
            ST_Distance(
                e.ubicacion,
                LEAD(e.ubicacion) OVER (PARTITION BY re.route_id ORDER BY re.orden),
                false
            ) AS metros
        FROM ruta_estaciones re
        JOIN estaciones e ON e.stop_id = re.stop_id
        LEFT JOIN tiempos_tramo tt
          ON tt.route_id = re.route_id AND tt.estacion_origen = re.stop_id
        WHERE re.route_id IN (SELECT route_id FROM destino)
    )
    SELECT
        ec.route_id,
        ec.vehicle_id,
        ec.label,
        ec.orden_destino - ec.orden_origen                    AS estaciones_restantes,
        SUM(COALESCE(t.segundos_medidos, t.metros / $4))      AS segundos_recorrido,
        EXTRACT(EPOCH FROM NOW() - ec.detectado_en)           AS segundos_desde_paso,
        SUM(t.metros)                                         AS metros_recorrido,
        ec.metros_avanzados
    FROM en_camino ec
    JOIN tramos t
      ON t.route_id = ec.route_id
     AND t.orden >= ec.orden_origen
     AND t.orden <  ec.orden_destino
    GROUP BY ec.route_id, ec.vehicle_id, ec.label, ec.orden_destino, ec.orden_origen,
             ec.detectado_en, ec.metros_avanzados
"""
# Autobuses que van hacia la estación $1, por cada ruta que pasa por ella:
#   1. destino: las rutas de la estación y su posición (orden) en cada una.
#   2. candidatos: vehículos que hoy recorren alguna de esas rutas y cuya
#      posición es vigente ($2 minutos, como en el mapa).
#   3. en_camino: de esos, los que pasaron por una estación ANTERIOR a la
#      de destino en los últimos $3 minutos. Se toma el último paso del
#      vehículo en cualquier ruta: si fue en otra, cambió de ruta y no
#      cuenta. Sin un paso reciente no se sabe por dónde va. También mide
#      cuánto se ha alejado de esa estación según su GPS.
#   4. tramos: tiempo medido y distancia (línea recta) de cada tramo de esas
#      rutas. Si un tramo nunca se ha medido, su tiempo se estima con la
#      distancia a $4 metros por segundo.
#   5. Suma tiempos y distancias desde la última estación del vehículo hasta
#      la de destino.
# Rendimiento (medido con datos reales, ~700 vehículos vigentes):
#   - Los CTE son MATERIALIZED para que Postgres filtre primero los vehículos
#     de estas rutas y busque el último paso una vez por vehículo. Sin eso,
#     une todo antes y lo buscaba ~26 mil veces (225 ms).
#   - Las distancias se calculan sobre la esfera (false) y no sobre el
#     elipsoide: varias veces más rápido, con una diferencia de ~0.3%.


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


async def get_vehiculos_hacia_estacion(
    conn: asyncpg.Connection,
    stop_id: str,
    vigencia_minutos: int,
    antiguedad_maxima_paso_minutos: int,
    velocidad_respaldo_mps: float,
) -> list[VehiculoHaciaEstacion]:
    """
    Autobuses que todavía no llegan a una estación, en todas sus rutas.

    Args:
        conn: Conexión activa a PostgreSQL.
        stop_id: Estación de destino.
        vigencia_minutos: Antigüedad máxima de la posición del vehículo.
        antiguedad_maxima_paso_minutos: Antigüedad máxima de su último paso
            por una estación.
        velocidad_respaldo_mps: Velocidad para estimar los tramos que nunca
            se han medido, en metros por segundo.

    Returns:
        Un VehiculoHaciaEstacion por autobús en camino (puede haber varios
        por ruta). Lista vacía si no hay ninguno.
    """
    filas = await conn.fetch(
        _SQL_VEHICULOS_HACIA_ESTACION,
        stop_id,
        vigencia_minutos,
        antiguedad_maxima_paso_minutos,
        velocidad_respaldo_mps,
    )
    return [VehiculoHaciaEstacion(**dict(f)) for f in filas]
