"""
Punto de entrada de la aplicacion.
"""

from contextlib import asynccontextmanager

import logging
import time
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.util import get_remote_address
from slowapi.middleware import SlowAPIMiddleware
from slowapi.errors import RateLimitExceeded


from app.api.routes import debug, health
from app.controllers import estaciones_controller, mapa_controller, pasos_controller
from app.core.config import get_settings
from app.db.session import close_pool, init_models

settings = get_settings()

# Config de login
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)

# Rate limiter: 100 peticiones por minuto por IP en cada URL. Con
# default_limits, slowapi lleva un contador por path: /estaciones/a/estado y
# /estaciones/b/estado cuentan aparte; los parámetros de query no.
limiter = Limiter(key_func=get_remote_address, default_limits=["100/minute"])


# El worker de polling NO corre aquí: es otro proceso (app/worker_main.py).
@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_models()
    yield
    await close_pool()


# En producción no se publica la documentación interactiva.
es_produccion = settings.environment == "production"

app = FastAPI(
    title=settings.app_name,
    description="Sistema de monitoreo en tiempo real de Metrobus CDMX",
    version="0.1.0",
    lifespan=lifespan,
    docs_url=None if es_produccion else "/docs",
    redoc_url=None if es_produccion else "/redoc",
    openapi_url=None if es_produccion else "/openapi.json",
)

# Compresión gzip de las respuestas de más de 500 bytes, si el cliente la
# acepta (los navegadores siempre). El GeoJSON del mapa baja a 1/5-1/8 de su
# tamaño: /mapa/vehiculos, que el frontend pide cada 30 s, de ~163 a ~19 KB.
# Nivel 5 y no el 9 por defecto: con el GeoJSON de las rutas el 9 tarda ~100 ms
# (bloqueando la API) para comprimir ~1% más.
# Va antes que los demás middlewares para quedar junto a los endpoints: el de
# slowapi reenvía la respuesta en partes y, si gzip la recibiera así, la
# trataría como streaming y comprimiría también las de menos de 500 bytes.
app.add_middleware(GZipMiddleware, minimum_size=500, compresslevel=5)

# Config rate limiter
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
app.add_middleware(SlowAPIMiddleware)

# Config de cors: en desarrollo cualquier origen; en producción solo los
# de CORS_ORIGINS (el dominio del frontend).
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins if es_produccion else ["*"],
    allow_methods=["GET"],
    allow_headers=["*"],
    allow_credentials=True,
)

# Config del middleware de loggin.
@app.middleware("http")
async def log_requests(request: Request, call_next):
    start_time = time.time()
    response = await call_next(request)
    process_time = time.time() - start_time
    logger.info(
        f"{request.client.host} - {request.method} {request.url.path} "
        f"{response.status_code} - {process_time:.3f}s"
    )
    return response

#Config rutas
app.include_router(health.router)
app.include_router(estaciones_controller.router)
app.include_router(pasos_controller.router)
app.include_router(mapa_controller.router)


@app.get("/")
async def root():
    return {
        "mensaje": f"{settings.app_name} corriendo",
        "docs": app.docs_url,
    }