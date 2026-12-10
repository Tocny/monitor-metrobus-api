# Monitor Metrobús API

API del sistema de monitoreo en tiempo real del Metrobús de la CDMX.
Detecta el momento en que un autobús pasa por una estación y
brinda esa información a través de una API REST con datos
en formato GeoJSON.

## Funcion

- Autentica contra la API de SONDA (operador del sistema GTFS de
  Metrobús) y actualiza cada 30 segundos.
- Detecta cuándo un vehículo entra al radio de una estación y registra
  el evento.
- Expone endpoints REST para consultar la estación más cercana a un
  punto GPS, el historial (volumen limitado) de pasos por estación y ruta, y datos
  geográficos en GeoJSON para visualización en mapas.

## Stack

- **Python 3.12**, **FastAPI**, **asyncpg**
- **PostgreSQL 16** + **PostGIS 3.4**
- **Docker Compose**

## Arquitectura

El proyecto sigue el patrón **Controller → Service → Repository**:

```
app/
  controllers/       # Manejo de HTTP: recibe requests, devuelve responses
  services/          # Lógica de negocio: worker de polling, cliente del feed, funciones geo
  repositories/      # Acceso a datos: SQL con asyncpg.
  entities/          # Contratos de datos entre capas (usamos Pydantic)
  db/                # Conexión a BD y DDL del esquema
  core/              # Configuración (variables de entorno)
  api/routes/        # Endpoints de prueba y salud del sistema.
  main.py            # Proceso de la API
  worker_main.py     # Proceso del worker (polling del feed y frecuencias)
scripts/             # ETL de datos estáticos
```

## Base de datos

### Tablas estáticas
Cargadas una sola vez desde el GTFS estático oficial:

| Tabla | Descripción |
|-------|-------------|
| `rutas` | rutas/ramales con nombre, color y agencia |
| `estaciones` | estaciones con coordenadas y ubicacion |
| `ruta_estaciones` | Relación ruta-estación con sentido y orden |
| `shapes` | puntos de polilínea para trazar las rutas en el mapa |

### Tablas dinámicas
Alimentadas por el worker de polling:

| Tabla | Descripción |
|-------|-------------|
| `vehiculos_actuales` | Última posición de cada vehículo activo, 1 registro por vehiculo | 
| `pasos_registrados` | Eventos confirmados de paso por estación, maximo 30 registros por estacion-ruta |
| `frecuencias` | Intervalo promedio entre autobuses por estación-ruta, recalculado cada 5 minutos |

## Endpoints

### Estaciones
```
GET /estaciones/cercana?lat={lat}&lon={lon}
```
La estación más cercana usando el índice GIST de PostGIS, regresa algo como:
```
http://localhost:8000/estaciones/cercana?lat=19.3947&lon=-99.1433

stop_id	"f85782"
nombre	"Álamos"
lat	19.39472362659874
lon	-99.14292840265595
```

```
GET /estaciones/{stop_id}/estado
```
Todas las rutas que pasan por una estación y el último paso registrado
de cada una. Es el endpoint principal para el que se creó el proyecto.

Cada ruta incluye `frecuencia_minutos`: el intervalo promedio entre
autobuses en los últimos 30 minutos. Es `null` si en ese lapso no hubo
pasos suficientes para calcularlo (por ejemplo, de noche).

Cada ruta incluye también `proximo`: el próximo autobús de esa ruta en
llegar a la estación, con su ETA (ver [ETA](#eta-próximo-autobús)). Es
`null` si no hay ningún autobús en camino con datos recientes.
```json
"proximo": {
  "vehicle_id": "69402",
  "label": "1188",
  "llega_en_minutos": 4.5,
  "estaciones_restantes": 3
}
```
```
http://localhost:8000/estaciones/319cb7/estado

stop_id	"319cb7"
nombre	"Indios Verdes L1"
rutas	
0	
route_id	"19492"
nombre_corto	"1"
nombre_largo	"L01a01-1 indios verdes - dr. gálvez"
color	"#D40D0D"
ultimo_paso	
vehicle_id	"69475"
label	"1034"
detectado_en	"2026-07-14T01:44:42+00:00"
1	
route_id	"19494"
nombre_corto	"1"
nombre_largo	"L01a02-1 indios verdes - insurgentes"
color	"#D40D0D"
ultimo_paso	
vehicle_id	"69514"
label	"1123"
detectado_en	"2026-07-17T18:53:44+00:00"
2	
route_id	"19499"
nombre_corto	"1"
nombre_largo	"L01a07-1 indios verdes - el caminero"
color	"#D40D0D"
ultimo_paso	
vehicle_id	"70147"
label	"1071"
detectado_en	"2026-07-14T20:10:05+00:00"
3	
route_id	"19997"
nombre_corto	"1"
nombre_largo	"L01a05-1 indios verdes - col. del valle"
color	"#D40D0D"
ultimo_paso	null
4	
route_id	"20295"
nombre_corto	"1"
nombre_largo	"L31a31-1 indios verdes - pueblo sta cruz atoyac"
color	"#42A76B"
ultimo_paso	
vehicle_id	"69734"
label	"759"
detectado_en	"2026-07-17T18:49:56+00:00"
```

### Pasos
```
GET /estaciones/{stop_id}/ultimo-paso?route_id={route_id}
```
Último paso confirmado de una ruta en una estación.

```
GET /estaciones/{stop_id}/pasos?route_id={route_id}
```
Historial reciente de pasos (maximo 30).

### GeoJSON para implementacion con mapa
```
GET /mapa/estaciones  
```
FeatureCollection de puntos (estaciones del sistema)

Propiedades de cada estación:

| Campo | Qué es |
|---|---|
| `stop_id` | Identificador de la estación |
| `nombre` | Nombre tal como viene en el GTFS |
| `route_ids` | Rutas que paran en ella según el GTFS (cada `route_id` una vez, ordenados; `[]` si ninguna). Con `/mapa/rutas` sirven para filtrar o colorear las estaciones por línea sin pedir el estado de cada una |

```
GET /mapa/vehiculos    
```
FeatureCollection de puntos (posiciones de vehiculos en tiempo real)

Propiedades de cada vehículo:

| Campo | Qué es |
|---|---|
| `vehicle_id` | Identificador del vehículo en el feed |
| `label` | Número visible del autobús |
| `route_id` | Ruta que recorre; `null` si no tiene viaje asignado (en una muestra del feed, ~1 de cada 4, casi todos detenidos) |
| `velocidad` | En **km/h**, tal como la manda SONDA (GTFS-RT la define en m/s, pero el feed no la sigue) |
| `estacion_actual_id` | Estación en cuyo radio está; `null` si va entre estaciones |
| `reportado_en` | Hora (UTC) en que el autobús reportó esa posición, p. ej. `"2026-12-10T04:21:12+00:00"` |

```
GET /mapa/rutas      
```
FeatureCollection de LineStrings (trazos de línea para dibujar el mapa.)

Para que el mapa cargue ligero:

- **Compresión:** las respuestas de más de 500 bytes se mandan con gzip
  cuando el cliente lo acepta (los navegadores lo hacen solos).
- **Coordenadas con 7 decimales** (~1 cm): no se nota ni con el zoom máximo
  de MapLibre (22, donde 1 pixel mide ~1.8 cm).
- **Caché de estaciones y rutas:** solo cambian al recargar el GTFS, así que
  la API las guarda en memoria (las vuelve a armar cada 10 minutos) y las
  manda con `ETag` y `Cache-Control: no-cache`. El navegador las guarda y en
  cada visita pregunta si cambiaron; si no, la API responde `304` sin cuerpo.
  El frontend no tiene que hacer nada: `fetch` lo maneja solo.
- `/mapa/vehiculos` no se cachea: cambia cada 30 segundos.

Medido con el GTFS real y 835 vehículos simulados:

| Endpoint | Sin comprimir | Con gzip | Si el navegador ya lo tiene |
|---|---|---|---|
| `/mapa/estaciones` | 77 KB | 10.8 KB | 304, 0 KB |
| `/mapa/vehiculos` | ~163 KB | ~19 KB | (no aplica) |
| `/mapa/rutas` | 593 KB | 120 KB | 304, 0 KB |

### Salud del sistema
```
GET /health 
```
Estado de la app (status, app, ambiente, conexión a la db y estado del
worker de polling). `status` es `"degraded"` si la base de datos no
responde o si el worker lleva más de 3 ciclos sin procesar el feed
(por ejemplo, porque SONDA rechaza el login). En `worker` se reporta el
último ciclo exitoso, cuántos vehículos traía el feed y cuánto tardó.


## Requisitos

- Docker
- Docker Compose
- Credenciales de acceso a la API de SONDA.
- Archivo GTFS estático proporcionado por el Metrobus (es un archivo `.zip`)

## Instalación

```bash
# 1. Levantar los contenedores (api + worker + PostgreSQL/PostGIS)
docker compose up --build

# 2. Verificar que esté saludable
curl http://localhost:8000/health

# 3. Cargar los datos estáticos del GTFS
docker compose cp ./file.zip api:/code/file.zip
docker compose exec api python -m scripts.cargar_gtfs_estatico /code/file.zip
```

El worker de polling corre en su propio contenedor (`worker`) y comienza
a detectar pasos de inmediato. La API y el worker son procesos separados:
reiniciar la API no interrumpe la detección. Debe haber una sola instancia
del worker. Sus logs se ven con `docker compose logs -f worker`.

## Despliegue en producción

Pensado para un servidor (VPS) con Docker. `docker-compose.prod.yml`
levanta tres contenedores: `api`, `worker` y `db`. En pruebas, cada uno usa
unos 40 MB de RAM, así que basta con un servidor de 1 GB.

```bash
# 1. En el servidor: clonar y configurar
git clone https://github.com/Tocny/monitor-metrobus-api.git
cd monitor-metrobus-api
cp .env.example .env   # credenciales de SONDA, contraseña de la BD y CORS_ORIGINS

# 2. Construir y levantar
docker compose -f docker-compose.prod.yml up -d --build

# 3. Cargar el GTFS estático (la primera vez, y cuando el Metrobús lo actualice)
docker compose -f docker-compose.prod.yml cp ./Metrobus_GTFS_ESTATICO.zip api:/tmp/gtfs.zip
docker compose -f docker-compose.prod.yml exec api python -m scripts.cargar_gtfs_estatico /tmp/gtfs.zip
#    El mapa muestra las estaciones y rutas nuevas en máximo 10 minutos;
#    para verlas de inmediato: docker compose -f docker-compose.prod.yml restart api

# 4. Verificar: "status": "ok" y "environment": "production"
curl http://127.0.0.1:8000/health
```

Tip: si agregas `COMPOSE_FILE=docker-compose.prod.yml` al `.env` del
servidor, basta con escribir `docker compose ...` sin el `-f`.

Qué cambia respecto a desarrollo:

| | Desarrollo (`docker-compose.yml`) | Producción (`docker-compose.prod.yml`) |
|---|---|---|
| Código | Montado desde la carpeta, con recarga automática | El de la imagen construida |
| `/docs` | Visible | Desactivado |
| CORS | Cualquier origen | Solo `CORS_ORIGINS` |
| API | Puerto 8000 abierto | Solo en `127.0.0.1` (detrás de un proxy) |
| Base de datos | Puerto 5432 abierto | Sin publicar |
| Logs de Docker | Sin límite | Rotación (5 archivos de 10 MB por contenedor) |

### HTTPS y proxy

La API solo escucha en `127.0.0.1:8000` del servidor. Para publicarla se
pone delante un proxy con HTTPS. Con [Caddy](https://caddyserver.com/), que
obtiene y renueva el certificado solo, el `Caddyfile` queda así:

```
api.tudominio.com {
    reverse_proxy 127.0.0.1:8000
}
```

El proxy manda la IP real del usuario en `X-Forwarded-For` y la API la usa
para el rate limit: 100 peticiones por minuto por IP en cada URL (cada
`/estaciones/{stop_id}/estado` cuenta aparte; los parámetros de query no).
Al pasarse, la API responde `429` con `{"error": "Rate limit exceeded: 100
per 1 minute"}`. Sin la IP real, todos los usuarios compartirían el límite
como si fueran uno solo.

El `Caddyfile` no necesita `encode`: la API ya comprime sus respuestas.

### Operación

- **Actualizar:** `git pull && docker compose -f docker-compose.prod.yml up -d --build`.
  El esquema se crea y actualiza solo al arrancar (solo cambios aditivos).
- **Logs:** `docker compose -f docker-compose.prod.yml logs -f worker` (o `api`).
- **Worker:** una sola instancia. No escalarlo con `--scale`, porque cada
  instancia procesa el feed completo.
- **Monitoreo:** `/health` responde siempre 200. Un monitor externo debe
  buscar `"status":"ok"` en el cuerpo de la respuesta, no solo el código HTTP.
- **Respaldo de la BD:**
  `docker compose -f docker-compose.prod.yml exec db pg_dump -U metrobus metrobus > respaldo.sql`

## Detección de pasos

Un paso se confirma cuando un vehículo transiciona de **fuera** a
**dentro** del radio de una estación (70 metros por defecto,
configurable con `STATION_RADIUS_METERS`). El timestamp registrado
corresponde al GPS del vehículo.

- Si dos estaciones de la ruta quedan dentro del radio, se toma la más cercana.
- Si el mismo vehículo vuelve a entrar a la misma estación y ruta en menos
  de 5 minutos, se descarta: suele ser ruido del GPS en el borde del radio.

## ETA (próximo autobús)

En el GTFS de Metrobús, cada sentido de cada servicio es una ruta distinta
(`route_id`). Por ejemplo, "L01a01-1 indios verdes - dr. gálvez" y
"L01a01-2 dr. gálvez - indios verdes" son dos rutas. Por eso el ETA se
calcula por ruta, igual que el resto de `/estaciones/{stop_id}/estado`.

1. **Tiempo de cada tramo.** Cada 5 minutos el worker mide cuánto tarda un
   autobús de una estación a la siguiente: la mediana de los pasos
   consecutivos de un mismo autobús en los últimos 60 minutos
   (`ETA_VENTANA_MINUTOS`). Se descartan los pares de más de 20 minutos
   (esperas en terminal). Un tramo sin pasos recientes conserva su último
   valor, y uno que nunca se ha medido se estima con la distancia a 15 km/h.
2. **ETA.** Para cada autobús vigente que ya pasó por una estación anterior
   de la ruta (en los últimos 20 minutos), se suman los tramos que le
   faltan y se estima lo que ya avanzó de dos formas: por el tiempo desde
   su último paso y por la distancia según su GPS. Se toma la estimación
   más conservadora. Así, un autobús detenido (tráfico, terminal, fuera de
   servicio) no aparece "llegando" solo porque pasó el tiempo. Se muestra
   el que llega primero.

Precisión medida con pasos reales: cada predicción usa solo los 60 minutos
anteriores, como en producción, y se compara con lo que el autobús tardó.

| Estaciones antes | Tarda (mediana) | Error mediano | Error p90 |
|---|---|---|---|
| 1–2 | 2.8 min | 0.5 min | 1.5 min |
| 3–5 | 8.0 min | 0.8 min | 2.5 min |
| 6–10 | 15.8 min | 1.1 min | 3.4 min |
| 11–20 | 27.2 min | 1.6 min | 4.3 min |

Con datos reales, la consulta tarda ~8 ms y el endpoint completo ~15 ms.

Límites:
- Solo se consideran autobuses que ya van en la ruta. Uno que viene en el
  sentido contrario y está por dar la vuelta en la terminal no aparece
  hasta que pasa por la primera estación.
- Una estación servida por varios servicios del mismo corredor muestra un
  ETA por servicio, no uno combinado.

## Notas

La API de SONDA devuelve URLs con vigencia de 10
minutos. El cliente las cachea y
las renueva antes de que expiren, sin intervención
manual.

Los timestamps del feed están en Unix epoch (UTC).

Las posiciones con más de 5 minutos de antigüedad (configurable con
`VEHICULO_VIGENCIA_MINUTOS`) se ignoran: no generan pasos y no aparecen
en `/mapa/vehiculos`. Así se descartan autobuses que dejaron de reportar
y GPS con el reloj desfasado.

Los datos de latitud y longitud están en grados decimales WGS84