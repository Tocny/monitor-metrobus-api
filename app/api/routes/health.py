"""
Endpoints de verificación de salud del servicio.

Proporciona un endpoint estándar de health check (/health) que permite
verificar que la aplicación está funcionando correctamente, que la
configuración se carga desde variables de entorno, y que la conexión
a la base de datos está activa.

"""

from fastapi import APIRouter

from app.core.config import get_settings
from app.db.session import check_db_connection
from app.services.worker import estado_polling

# Router para endpoints de salud
router = APIRouter(tags=["health"])


@router.get("/health")
async def health_check():
    """
    Endpoint de verificación de salud del servicio.

    Realiza las siguientes comprobaciones:
        1. Carga la configuración desde variables de entorno (con Settings).
        2. Intenta establecer una conexión con la base de datos PostgreSQL
           (ejecuta "SELECT 1" para verificar que responde).
        3. Revisa que el worker de polling haya completado un ciclo
           recientemente (si SONDA rechaza el login o no responde, la API
           sigue viva pero deja de detectar pasos).
        4. Devuelve un resumen del estado.

    El estado puede ser:
        - "ok": La base de datos responde y el worker está procesando el feed.
        - "degraded": La aplicación responde, pero la base de datos o el
          worker no.

    El código HTTP siempre es 200; el detalle va en el cuerpo.

    Returns:
        Diccionario con los siguientes campos:
            - status: "ok" o "degraded".
            - app: Nombre de la aplicación.
            - environment: Entorno de ejecución.
            - database_connected: Booleano que indica si la BD responde.
            - worker: Estado del worker de polling (ver estado_polling()).

    Example:
        GET /health
        Response:
        {
            "status": "ok",
            "app": "Monitor Metrobus API",
            "environment": "development",
            "database_connected": true,
            "worker": {
                "ok": true,
                "ultimo_ciclo": "2026-12-09T18:20:31.512+00:00",
                "vehiculos": 829,
                "duracion_ciclo_segundos": 1.84
            }
        }

        Si SONDA lleva varios ciclos sin responder:
        {
            "status": "degraded",
            ...
            "database_connected": true,
            "worker": {"ok": false, "ultimo_ciclo": "...", ...}
        }
    """
    settings = get_settings()
    db_ok = await check_db_connection()
    worker = await estado_polling()

    return {
        "status": "ok" if db_ok and worker["ok"] else "degraded",
        "app": settings.app_name,
        "environment": settings.environment,
        "database_connected": db_ok,
        "worker": worker,
    }