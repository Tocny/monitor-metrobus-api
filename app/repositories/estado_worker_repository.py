"""
Repository del estado del worker.

Acceso a la tabla `estado_worker`, que tiene una sola fila (id = 1) con el
último ciclo exitoso del worker de polling.

Dependencias:
    - asyncpg
    - app.entities.estado_worker.EstadoWorker
"""

import asyncpg

from app.entities.estado_worker import EstadoWorker

# Consultas SQL

_SQL_GUARDAR = """
    INSERT INTO estado_worker (id, ultimo_ciclo, vehiculos, duracion_ciclo_segundos)
    VALUES (1, $1, $2, $3)
    ON CONFLICT (id) DO UPDATE SET
        ultimo_ciclo            = EXCLUDED.ultimo_ciclo,
        vehiculos               = EXCLUDED.vehiculos,
        duracion_ciclo_segundos = EXCLUDED.duracion_ciclo_segundos
"""
# UPSERT sobre la única fila: la tabla nunca crece.

_SQL_GET = """
    SELECT ultimo_ciclo, vehiculos, duracion_ciclo_segundos
    FROM estado_worker
    WHERE id = 1
"""


# Funciones

async def guardar_estado_worker(conn: asyncpg.Connection, estado: EstadoWorker) -> None:
    """
    Guarda el resultado del último ciclo exitoso, reemplazando el anterior.

    Args:
        conn: Conexión activa a PostgreSQL.
        estado: Resultado del ciclo.
    """
    await conn.execute(
        _SQL_GUARDAR,
        estado.ultimo_ciclo,
        estado.vehiculos,
        estado.duracion_ciclo_segundos,
    )


async def get_estado_worker(conn: asyncpg.Connection) -> EstadoWorker | None:
    """
    Lee el resultado del último ciclo exitoso del worker.

    Args:
        conn: Conexión activa a PostgreSQL.

    Returns:
        EstadoWorker, o None si el worker todavía no completa ningún ciclo.
    """
    fila = await conn.fetchrow(_SQL_GET)
    return EstadoWorker(**dict(fila)) if fila else None
