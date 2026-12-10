"""
Mide en vivo qué tan preciso es el ETA, usando solo la URL de la API.

Cada `--intervalo` segundos consulta /estaciones/{stop_id}/estado de las
estaciones elegidas y anota cada predicción ("el autobús 1188 de la ruta X
llega en 4.5 min"). Cuando ese autobús pasa de verdad por la estación
(aparece en el último paso o en /estaciones/{stop_id}/pasos), compara la
hora real con la estimada. Al final imprime el error por horizonte.

Uso, con la API y el worker corriendo:

    # Desde la raíz del repo (con el venv activado)
    python -m scripts.validar_eta --estaciones fa0798 fa0796 --minutos 30

    # O dentro del contenedor, sin instalar nada
    docker compose exec api python -m scripts.validar_eta --minutos 30

    # Contra un servidor
    python -m scripts.validar_eta --url https://api.tudominio.com --minutos 30

Sin --estaciones elige 5 al azar. Para encontrar el stop_id de una estación:
GET /estaciones/cercana?lat=...&lon=...

Cómo leer el resultado:
    - La hora "real" es la del paso que detecta el worker, que consulta el
      feed cada 30 s. Errores de menos de ~0.5 min están dentro del ruido.
    - "No se detectó" no siempre es un error del ETA: el worker no alcanza
      a ver ~9% de las pasadas por una estación (el autobús entra y sale
      del radio entre dos consultas del feed). También cuenta los autobuses
      que cambiaron de ruta o dejaron de reportar.
    - Cada consulta vuelve a predecir los mismos autobuses (cada vez más
      cerca). Por eso hay varias predicciones por llegada, a distintos
      horizontes, que es justo lo que se quiere medir.
    - La API limita a 100 peticiones por minuto por IP. Con los valores por
      defecto (5 estaciones cada 30 s) se usan ~10-20 por minuto.
"""

import argparse
import asyncio
import csv
import random
import statistics as st
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone

import httpx

HOLGURA = timedelta(seconds=60)
"""Un paso cuenta como la llegada si ocurrió a lo más 60 s antes de la
predicción: el worker fecha el paso con la hora del GPS, que puede ir un
poco atrás de la hora en que se hizo la consulta."""

GRUPOS = [(0, 2), (2, 5), (5, 10), (10, 20), (20, 999)]
"""Horizontes (minutos estimados) para agrupar el error."""


@dataclass
class Prediccion:
    stop_id: str
    estacion: str
    route_id: str
    ruta: str
    vehicle_id: str
    label: str | None
    hecha_en: datetime
    minutos: float
    estaciones_restantes: int
    llegada_real: datetime | None = None
    no_detectada: bool = False

    @property
    def estimada(self) -> datetime:
        return self.hecha_en + timedelta(minutes=self.minutos)

    @property
    def error_min(self) -> float:
        """Real - estimado, en minutos. Positivo: llegó después de lo estimado."""
        return (self.llegada_real - self.estimada).total_seconds() / 60


def _hora(texto: str) -> datetime:
    return datetime.fromisoformat(texto.replace("Z", "+00:00"))


async def _get(cliente: httpx.AsyncClient, ruta: str, **params):
    """GET que espera y reintenta si se topa con el rate limit."""
    while True:
        resp = await cliente.get(ruta, params=params)
        if resp.status_code == 429:
            print("  (rate limit de la API: espero 60 s)")
            await asyncio.sleep(60)
            continue
        resp.raise_for_status()
        return resp.json()


def _resolver(pendientes: list[Prediccion], vehicle_id: str, detectado_en: datetime) -> None:
    """Marca como llegadas las predicciones de ese autobús hechas antes del paso."""
    for p in pendientes:
        if p.vehicle_id == vehicle_id and p.llegada_real is None and detectado_en >= p.hecha_en - HOLGURA:
            p.llegada_real = detectado_en


async def medir(url: str, estaciones: list[str], minutos: float, intervalo: float, espera_max: float) -> list[Prediccion]:
    predicciones: list[Prediccion] = []
    revisado_pasos: dict[tuple[str, str], datetime] = {}
    inicio = datetime.now(timezone.utc)
    fin_predicciones = inicio + timedelta(minutes=minutos)

    async with httpx.AsyncClient(base_url=url, timeout=20) as cliente:
        if not estaciones:
            geo = await _get(cliente, "/mapa/estaciones")
            estaciones = random.sample([f["properties"]["stop_id"] for f in geo["features"]], 5)
        print(f"Estaciones: {', '.join(estaciones)}")
        print(f"Predicciones durante {minutos:g} min (cada {intervalo:g} s); luego espero hasta {espera_max:g} min a que lleguen.\n")

        while True:
            ahora = datetime.now(timezone.utc)
            prediciendo = ahora < fin_predicciones

            for stop_id in estaciones:
                estado = await _get(cliente, f"/estaciones/{stop_id}/estado")
                for ruta in estado["rutas"]:
                    pendientes = [
                        p for p in predicciones
                        if p.stop_id == stop_id and p.route_id == ruta["route_id"]
                        and p.llegada_real is None and not p.no_detectada
                    ]
                    # 1. ¿Llegó alguno de los que esperábamos? (último paso, sin peticiones extra)
                    if ruta["ultimo_paso"]:
                        _resolver(pendientes, ruta["ultimo_paso"]["vehicle_id"], _hora(ruta["ultimo_paso"]["detectado_en"]))

                    # 2. Si alguno ya debió llegar y no apareció como último paso (pasaron
                    #    dos autobuses entre consultas), se revisa el historial de pasos.
                    atrasadas = [p for p in pendientes if p.llegada_real is None and ahora > p.estimada + timedelta(minutes=2)]
                    clave = (stop_id, ruta["route_id"])
                    if atrasadas and ahora - revisado_pasos.get(clave, inicio - timedelta(hours=1)) > timedelta(minutes=2):
                        revisado_pasos[clave] = ahora
                        for paso in await _get(cliente, f"/estaciones/{stop_id}/pasos", route_id=ruta["route_id"]):
                            _resolver(atrasadas, paso["vehicle_id"], _hora(paso["detectado_en"]))
                    for p in atrasadas:
                        # Ya muy pasada su hora: no se detectó la llegada.
                        if p.llegada_real is None and ahora > p.estimada + max(timedelta(minutes=15), timedelta(minutes=2 * p.minutos)):
                            p.no_detectada = True

                    # 3. Nueva predicción.
                    if prediciendo and ruta["proximo"]:
                        prox = ruta["proximo"]
                        predicciones.append(Prediccion(
                            stop_id=stop_id, estacion=estado["nombre"],
                            route_id=ruta["route_id"], ruta=ruta["nombre_largo"] or ruta["route_id"],
                            vehicle_id=prox["vehicle_id"], label=prox["label"],
                            hecha_en=ahora, minutos=prox["llega_en_minutos"],
                            estaciones_restantes=prox["estaciones_restantes"],
                        ))

            comprobadas = [p for p in predicciones if p.llegada_real]
            pendientes_total = sum(1 for p in predicciones if p.llegada_real is None and not p.no_detectada)
            err = f", error mediano {st.median(abs(p.error_min) for p in comprobadas):.1f} min" if comprobadas else ""
            print(f"{ahora.astimezone():%H:%M:%S}  predicciones {len(predicciones)}, comprobadas {len(comprobadas)}, pendientes {pendientes_total}{err}")

            if not prediciendo and (pendientes_total == 0 or ahora > fin_predicciones + timedelta(minutes=espera_max)):
                break
            await asyncio.sleep(intervalo)

    for p in predicciones:
        if p.llegada_real is None:
            p.no_detectada = True
    return predicciones


def reporte(predicciones: list[Prediccion]) -> None:
    comprobadas = [p for p in predicciones if p.llegada_real]
    no_detectadas = [p for p in predicciones if p.no_detectada]
    llegadas = {(p.stop_id, p.route_id, p.vehicle_id, p.llegada_real) for p in comprobadas}
    print(f"\n{len(predicciones)} predicciones: {len(comprobadas)} comprobadas ({len(llegadas)} llegadas distintas), "
          f"{len(no_detectadas)} sin llegada detectada")
    if not comprobadas:
        print("Sin llegadas comprobadas todavía: prueba más minutos o estaciones con más rutas.")
        return

    print("\nError = llegada real - llegada estimada (positivo: llegó después de lo estimado)\n")
    print(f"{'si decía':>10} | {'casos':>5} | {'error mediano':>13} | {'error p90':>9} | {'±1 min':>6} | {'±2 min':>6} | {'sesgo':>7}")
    for a, b in GRUPOS:
        g = [p for p in comprobadas if a <= p.minutos < b]
        if not g:
            continue
        abs_err = sorted(abs(p.error_min) for p in g)
        etiqueta = f"{a}-{b} min" if b < 999 else f"{a}+ min"
        print(f"{etiqueta:>10} | {len(g):>5} | {st.median(abs_err):>9.1f} min | {abs_err[int(len(g) * 0.9)]:>5.1f} min | "
              f"{100 * sum(e <= 1 for e in abs_err) / len(g):>5.0f}% | {100 * sum(e <= 2 for e in abs_err) / len(g):>5.0f}% | "
              f"{st.median(p.error_min for p in g):>+5.1f} min")


def main() -> None:
    parser = argparse.ArgumentParser(description="Mide en vivo la precisión del ETA usando la API.")
    parser.add_argument("--url", default="http://localhost:8000", help="URL base de la API")
    parser.add_argument("--estaciones", nargs="*", default=[], help="stop_id de las estaciones (por defecto, 5 al azar)")
    parser.add_argument("--minutos", type=float, default=30, help="Minutos durante los que se toman predicciones")
    parser.add_argument("--intervalo", type=float, default=30, help="Segundos entre consultas")
    parser.add_argument("--espera", type=float, default=20, help="Minutos extra para esperar llegadas al final")
    parser.add_argument("--csv", help="Guarda cada predicción en este archivo CSV")
    args = parser.parse_args()

    predicciones = asyncio.run(medir(args.url, args.estaciones, args.minutos, args.intervalo, args.espera))
    reporte(predicciones)

    if args.csv:
        with open(args.csv, "w", newline="", encoding="utf-8") as f:
            campos = list(asdict(predicciones[0]).keys()) + ["error_min"] if predicciones else []
            escritor = csv.DictWriter(f, fieldnames=campos)
            escritor.writeheader()
            for p in predicciones:
                escritor.writerow({**asdict(p), "error_min": round(p.error_min, 2) if p.llegada_real else None})
        print(f"\nDetalle guardado en {args.csv}")


if __name__ == "__main__":
    main()
